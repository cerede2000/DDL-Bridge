"""Défauts trouvés à la relecture de la livraison « navigateur et interactions »."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from conftest import catalog_provider
from ddl_bridge.integrations import rdt as rdt_module
from ddl_bridge.manual_browser.protocol import verify_grant
from ddl_bridge.manual_browser.server import Chromium, Manager, create_app
from ddl_bridge.sdk import InteractionRequired, InteractionSignal
from test_manual_browser import Driver, login, spec
from test_rdt import grab, only, process, rdt_settings, release

KEY = {"X-Api-Key": "admin-key"}
BROWSER_KEY = "b" * 40
EGRESS_KEY = "e" * 40
LOGIN = InteractionSignal(stage="login", reason="session_expired")


async def delivered(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    nzb = await grab(bridge)
    rdt.add_file(nzb)
    post = only(bridge.services.delivery).post_url
    return bridge, nzb, post


def replace_task(rdt, nzb, post, ident):
    """La tâche supprimée dans RDT, puis recréée par un nouveau grab."""
    del rdt.items[post]
    rdt.add_file(nzb)
    rdt.items[post]["torrentId"] = ident


async def test_new_task_after_accepted_delivery_is_fed(bridge_factory, tmp_path, rdt):
    bridge, nzb, post = await delivered(bridge_factory, tmp_path, rdt)
    assert await process(bridge) == "submitted"
    nzb = await grab(bridge)
    replace_task(rdt, nzb, post, "00000000-0000-0000-0000-0000000000aa")
    assert await process(bridge) == "submitted"
    assert [p["torrentId"][-2:] for p in rdt.link_posts] == ["01", "aa"]


async def test_old_uncertain_post_no_longer_blocks_a_new_task(bridge_factory, tmp_path, rdt):
    bridge, nzb, post = await delivered(bridge_factory, tmp_path, rdt)
    rdt.post_status = 500
    assert await process(bridge) == "waiting_rdt"
    rdt.post_status = None
    service = bridge.services.delivery
    service._update(post, post_attempted_at=time.time() - rdt_module.REPLAY_HOLD - 1)
    nzb = await grab(bridge)
    # La même tâche ne reçoit jamais un second envoi.
    assert await process(bridge) == "waiting_user"
    assert len(rdt.link_posts) == 1
    await grab(bridge)
    replace_task(rdt, nzb, post, "00000000-0000-0000-0000-0000000000bb")
    assert await process(bridge) == "submitted"
    assert len(rdt.link_posts) == 2


async def test_task_seen_but_never_fed_is_rearmed(bridge_factory, tmp_path, rdt):
    bridge, _, post = await delivered(bridge_factory, tmp_path, rdt)
    service = bridge.services.delivery
    item = await service.client.get_ddl(post)
    service._update(post, state="expired", torrent_id=item.torrent_id)
    await grab(bridge)
    assert await process(bridge) == "submitted"
    assert len(rdt.link_posts) == 1


async def test_states_written_by_an_older_version_are_reconciled(bridge_factory, tmp_path, rdt):
    bridge, _, post = await delivered(bridge_factory, tmp_path, rdt)
    service = bridge.services.delivery
    cases = (
        ({"state": "submitted", "send_state": "none"}, "accepted"),
        ({"state": "waiting_rdt", "send_state": "none", "post_attempted_at": 1.0}, "uncertain"),
        ({"state": "pending", "send_state": "accepted", "post_attempted_at": None}, "none"),
        ({"state": "pending", "send_state": "accepted", "post_attempted_at": 1.0}, "accepted"),
    )
    for values, expected in cases:
        service._update(post, **values)
        service.reconcile()
        assert service.get(post).send_state == expected, values


async def test_cancelled_delivery_refuses_the_grab_then_allows_it_later(
    bridge_factory, tmp_path, rdt
):
    bridge, _, post = await delivered(bridge_factory, tmp_path, rdt)
    service = bridge.services.delivery
    service._update(post, state="failed", detail="annulation_admin")
    (item,) = await bridge.items(t="movie", imdbid="tt0000001")
    assert (await bridge.nzb(item)).status_code == 410
    assert service.get(post).state == "failed"
    bridge.services.db.execute(
        "UPDATE deliveries SET updated_at = ? WHERE post_url = ?",
        (time.time() - rdt_module.CANCEL_HOLD - 1, post),
    )
    assert (await bridge.nzb(item)).status_code == 200
    assert service.get(post).state == "pending"


async def test_expired_interaction_does_not_lose_the_delivery(
    bridge_factory, tmp_path, rdt, monkeypatch
):
    bridge, _, _ = await delivered(bridge_factory, tmp_path, rdt)
    instance = bridge.services.registry.get("catalogue")
    original = instance.provider.get_links

    async def interrupted(*args):
        raise InteractionRequired(LOGIN)

    monkeypatch.setattr(instance.provider, "get_links", interrupted)
    assert await process(bridge) == "waiting_user"
    [first] = bridge.services.interactions.list()
    bridge.services.db.execute(
        "UPDATE interactions SET expires_at = ? WHERE id = ?", (time.time() - 1, first["id"])
    )
    assert await process(bridge) == "waiting_user"
    [second] = bridge.services.interactions.list()
    assert second["id"] != first["id"] and second["state"] == "waiting"
    monkeypatch.setattr(instance.provider, "get_links", original)
    assert bridge.services.interactions.cancel(second["id"], 0, "autre") is False
    bridge.services.db.execute(
        "UPDATE interactions SET expires_at = ? WHERE id = ?", (time.time() - 1, second["id"])
    )
    assert await process(bridge) == "submitted"
    assert len(rdt.link_posts) == 1
    assert bridge.services.interactions.list() == []


async def test_admin_action_and_reload_do_not_deadlock(bridge_factory, tmp_path, rdt, monkeypatch):
    from ddl_bridge.admin import routes

    bridge, _, _ = await delivered(bridge_factory, tmp_path, rdt)
    gate = bridge.services.configuration
    original = routes._body
    writers = []

    async def reload():
        async with gate.write():
            pass

    async def body(request, model):
        writers.append(asyncio.create_task(reload()))
        while not gate.writers:  # noqa: ASYNC110 - la barrière n'a pas d'évènement
            await asyncio.sleep(0)
        return await original(request, model)

    monkeypatch.setattr(routes, "_body", body)
    for action in ("open", "skip", "resume", "cancel"):
        response = await asyncio.wait_for(
            bridge.client.post(
                f"/admin/api/interactions/{action}",
                json={"id": "0" * 32, "generation": 0},
                headers=KEY,
            ),
            3,
        )
        assert response.status_code == 409
    await asyncio.wait_for(asyncio.gather(*writers), 3)


async def test_interaction_is_not_requested_again_at_each_search(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])])
    instance = bridge.services.registry.get("catalogue")
    calls = []

    async def interrupted(rel):
        calls.append(rel.ref)
        raise InteractionRequired(LOGIN)

    monkeypatch.setattr(instance.provider, "get_links", interrupted)
    assert await bridge.items(t="movie", q="Film") == []
    assert await bridge.items(t="movie", q="Film") == []
    assert len(calls) == 1
    [row] = bridge.services.interactions.list()
    assert row["kind"] == "qualification"
    bridge.services.resolver.forget_failures("catalogue")  # action validée
    assert await bridge.items(t="movie", q="Film") == []
    assert len(calls) == 2


async def test_account_pause_keeps_the_other_versions_counted(
    bridge_factory, tmp_path, monkeypatch
):
    data = [release(str(n), name=f"Film.2020.FRENCH.1080p.WEB-DL.x264-V{n}") for n in range(4)]
    bridge = await bridge_factory([catalog_provider(tmp_path, data)])
    instance = bridge.services.registry.get("catalogue")
    calls = []

    async def interrupted(rel):
        calls.append(rel.ref)
        raise InteractionRequired(LOGIN)

    monkeypatch.setattr(instance.provider, "get_links", interrupted)
    assert await bridge.items(t="movie", q="Film") == []
    assert len(calls) <= 2  # au plus les vérifications déjà parties
    assert len(bridge.services.interactions.list()) == len(calls)
    reply = await bridge.client.get("/api", params={"apikey": "nzb-key", "t": "movie", "q": "Film"})
    # Les versions non interrogées restent comptées, et le total n'est pas dit exact.
    assert 'total="4"' in reply.text
    assert reply.headers["x-ddl-total-exact"] == "false"
    assert len(bridge.services.interactions.list()) == len(calls)


@pytest.mark.parametrize(
    ("old", "expected"),
    [
        # L'ancienne version a renvoyé sans réponse : pas de succès supposé.
        ({"state": "waiting_rdt", "post_attempted_at": 1.0, "post_attempts": 1}, "uncertain"),
        # Elle n'a finalement rien envoyé : la tâche peut être servie.
        ({"state": "expired", "post_attempted_at": None, "post_attempts": 0}, "none"),
        ({"state": "failed", "post_attempted_at": None, "post_attempts": 0}, "none"),
    ],
)
async def test_accepted_state_left_by_an_older_version(
    bridge_factory, tmp_path, rdt, old, expected
):
    bridge, _, post = await delivered(bridge_factory, tmp_path, rdt)
    service = bridge.services.delivery
    service._update(post, send_state="accepted", torrent_id="t2", **old)
    service.reconcile()
    assert service.get(post).send_state == expected


async def test_uncertain_without_a_date_still_asks_for_help(bridge_factory, tmp_path, rdt):
    bridge, _, post = await delivered(bridge_factory, tmp_path, rdt)
    bridge.services.delivery._update(post, send_state="uncertain", post_attempts=1)
    assert await process(bridge) == "waiting_user"
    assert not rdt.link_posts


async def test_closing_does_not_wait_for_a_slow_browser_start():
    from ddl_bridge.manual_browser.client import ManualBrowser

    browser = ManualBrowser("http://sidecar", BROWSER_KEY)
    await browser.http.aclose()
    browser.http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200)),
        base_url="http://sidecar",
    )
    lease = browser.allocate("a" * 32, 1, "admin", "f", time.time() + 60)
    async with lease.lock:  # une ouverture en cours
        await asyncio.wait_for(browser.close_lease(lease), 1)
    assert not browser.leases
    await browser.close()


async def test_interaction_loop_survives_a_failure(bridge_factory, tmp_path, monkeypatch):
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])])
    services = bridge.services
    seen = []

    async def reap():
        seen.append(1)
        if len(seen) > 1:
            services._stop.set()
        raise RuntimeError("panne")

    monkeypatch.setattr(services, "reap_browsers", reap)
    await asyncio.wait_for(services._interaction_loop(), 5)
    assert len(seen) == 2


async def test_browser_receives_a_grant_not_the_signing_key(bridge_factory, tmp_path, monkeypatch):
    cfg = catalog_provider(
        tmp_path,
        [release()],
        domains=["example.test"],
        interaction_url="https://example.test/account",
    )
    bridge = await bridge_factory(
        [cfg],
        manual_browser_enabled=True,
        manual_browser_key=BROWSER_KEY,
        manual_egress_key=EGRESS_KEY,
    )
    services = bridge.services
    driver = Driver()
    entered, release_browser = asyncio.Event(), asyncio.Event()
    opening = driver.open

    async def slow(request):
        entered.set()
        await release_browser.wait()
        return await opening(request)

    driver.open = slow
    await services.manual_browser.http.aclose()
    services.manual_browser.http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(BROWSER_KEY, Manager(driver))),
        base_url="http://sidecar",
        headers={"Authorization": f"Bearer {BROWSER_KEY}"},
    )

    async def addresses(*args):
        return ["93.184.216.34"]

    monkeypatch.setattr("ddl_bridge.net.safety.resolve_host", addresses)
    instance = services.registry.get("catalogue")
    services.interactions.record_before(
        kind="search",
        member="recherche",
        provider=instance.id,
        profile="default",
        fingerprint=services.interaction_fingerprint(instance, "default"),
        account_scope="compte",
        signal=LOGIN,
        title="Synthétique",
    )
    row = services.interactions.list()[0]
    headers = await login(bridge.client)
    request = asyncio.create_task(
        bridge.client.post(
            "/admin/api/interactions/browser/open",
            json={"id": row["id"], "generation": row["generation"]},
            headers=headers,
        )
    )
    await asyncio.wait_for(entered.wait(), 3)

    async def reload():
        async with services.configuration.write():
            pass

    await asyncio.wait_for(reload(), 1)  # le lancement ne retient pas la barrière
    release_browser.set()
    assert (await asyncio.wait_for(request, 3)).status_code == 200
    sent = driver.opened[0]
    assert verify_grant(EGRESS_KEY, sent.grant, sent.id, "example.test")


async def test_browser_without_key_or_grant_refuses_to_open():
    try:
        await Chromium().open(spec())
    except ValueError as exc:
        assert "laissez-passer" in str(exc)
    else:
        raise AssertionError("ouverture sans laissez-passer")
