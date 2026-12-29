"""Lot 2 : remise des liens à la tâche DDL créée par RDT."""

from __future__ import annotations

import time

import pytest

from conftest import catalog_provider, wait_until

LINK = "https://1fichier.com/?abc123"


def release(ident="m1", name="Film.2020.FRENCH.1080p.WEB-DL-GRP", links=None, **extra):
    return {
        "id": ident,
        "name": name,
        "imdb_id": "tt0000001",
        "links": links or [{"url": LINK}],
        **extra,
    }


def rdt_settings(rdt, **extra):
    return {
        "rdt_link_delivery_enabled": True,
        "rdt_base_url": rdt.url,
        "rdt_username": "bridge",
        "rdt_password": "secret-rdt",
        "alldebrid_api_url": rdt.url,
        "demo": False,
        **extra,
    }


async def grab(bridge):
    """Newznab → NZB, comme Sonarr/Radarr après la redirection de Prowlarr."""
    (item,) = await bridge.items(t="movie", imdbid="tt0000001")
    response = await bridge.nzb(item)
    assert response.status_code == 200
    return response.content


def only(service):
    (delivery,) = service.list()
    return delivery


async def process(bridge):
    delivery = only(bridge.services.delivery)
    return await bridge.services.delivery.process(delivery.post_url)


async def test_404_then_single_delivery(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [release()])], **rdt_settings(rdt, rdt_poll_seconds=60)
    )
    nzb = await grab(bridge)
    assert await process(bridge) == "pending"  # 404 attendu avant réception par RDT
    assert rdt.link_posts == []
    rdt.add_file(nzb)
    assert await process(bridge) == "submitted"
    assert len(rdt.link_posts) == 1
    assert rdt.link_posts[0]["links"] == LINK
    assert await process(bridge) == "submitted"
    assert len(rdt.link_posts) == 1
    assert not any("UploadDdlLinks" in c for c in rdt.calls)


async def test_background_loop_delivers(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    await bridge.services.start()
    rdt.add_file(await grab(bridge))
    await wait_until(lambda: only(bridge.services.delivery).state == "submitted", 8)
    assert len(rdt.link_posts) == 1


@pytest.mark.parametrize("denied", [401, 403])
async def test_no_blind_replay_if_session_expires_during_post(
    bridge_factory, tmp_path, rdt, denied
):
    rdt.denied = denied
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(bridge))
    rdt.expire_sessions = True
    assert await process(bridge) == "waiting_rdt"
    # La reconnexion reste autorisée en lecture, pas une répétition du POST.
    assert await process(bridge) == "waiting_rdt"
    assert rdt.logins == 2
    assert rdt.calls.count("POST /Api/Torrents/DdlLinks") == 1
    assert not rdt.link_posts
    assert only(bridge.services.delivery).send_state == "uncertain"


async def test_bad_password_keeps_waiting(bridge_factory, tmp_path, rdt):
    rdt.password = "autre"
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(bridge))
    assert await process(bridge) == "pending"
    assert rdt.link_posts == []


async def test_job_already_fed_is_not_resent(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(bridge))
    next(iter(rdt.items.values()))["downloads"] = [{"path": "saisie-manuelle"}]
    assert await process(bridge) == "submitted"
    assert rdt.link_posts == []


async def test_restart_after_uncertain_post(bridge_factory, tmp_path, rdt):
    provider = catalog_provider(tmp_path, [release()])
    first = await bridge_factory([provider], **rdt_settings(rdt))
    nzb = await grab(first)
    rdt.add_file(nzb)
    post = only(first.services.delivery).post_url
    rdt.drop_after_post = True  # RDT a les liens, la réponse est perdue
    assert await process(first) == "waiting_rdt"
    assert first.services.delivery.get(post).post_attempted_at
    second = await bridge_factory([provider], **rdt_settings(rdt))  # même /data
    assert await second.services.delivery.process(post) == "submitted"
    assert len(rdt.link_posts) == 1


async def test_ambiguous_server_error_is_not_replayed(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(bridge))
    rdt.post_status = 500
    for _ in range(3):
        assert await process(bridge) == "waiting_rdt"
    assert await process(bridge) == "waiting_rdt"
    assert len(rdt.link_posts) == 1
    assert only(bridge.services.delivery).send_state == "uncertain"


async def test_identity_is_stable_and_unique(bridge_factory, tmp_path, rdt):
    releases = [
        release("page", "Film.2020.FRENCH.1080p.WEB-DL-GRP"),
        release("page", "Film.2020.FRENCH.720p.WEB-DL-GRP"),
    ]
    releases[1]["id"] = "page"  # deux qualités d'une même page
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, releases[:1], "a"),
            catalog_provider(tmp_path, releases[1:], "b"),
        ],
        **rdt_settings(rdt),
    )
    items = await bridge.items(t="movie", imdbid="tt0000001")
    posts = [(await bridge.nzb(i)).content for i in items]
    identities = {rdt.add_file(p) for p in posts}
    assert len(identities) == 2
    again = [(await bridge.nzb(i)).content for i in items]
    assert {rdt.add_file(p) for p in again} == identities
    for post in rdt.items:
        assert "apikey" not in post and "sig=" not in post and "?" not in post
        assert post.startswith("http://ddl-bridge:8787/releases/default/")


async def test_nzb_matches_official_example(bridge_factory, tmp_path, rdt):
    from xml.etree import ElementTree as ET

    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [release(name="Tom.&.Jerry.2020.FRENCH.1080p-GRP")])],
        **rdt_settings(rdt),
    )
    nzb = await grab(bridge)
    ns = "{http://www.newzbin.com/DTD/2003/nzb}"
    root = ET.fromstring(nzb)
    assert root.tag == f"{ns}nzb"
    meta = {m.get("type"): m.text for m in root.findall(f"{ns}head/{ns}meta")}
    assert set(meta) == {"name", "x-ddl-post", "x-ddl-source"}
    segment = root.find(f"{ns}file/{ns}segments/{ns}segment")
    assert segment.text.endswith("@ddl.invalid")
    assert root.find(f"{ns}file/{ns}groups/{ns}group").text == "alt.binaries.ddl"
    assert b"1fichier" not in nzb and b"nzb-key" not in nzb


async def test_addurl_never_creates_ddl_job_and_expires(bridge_factory, tmp_path, rdt):
    """Avec ``addurl``, RDT crée un NZB ordinaire : aucune tâche DDL n'apparaît."""
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [release()])],
        **rdt_settings(rdt, rdt_delivery_deadline_seconds=0),
    )
    await grab(bridge)
    assert await process(bridge) == "expired"
    assert "addfile" in only(bridge.services.delivery).detail
    assert rdt.link_posts == []


async def test_category_and_type_are_checked(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(bridge), category="autre")
    assert await process(bridge) == "failed"
    assert rdt.link_posts == []


async def test_protection_after_selection_waits_for_user(
    bridge_factory, tmp_path, rdt, media, monkeypatch
):
    catalog = [release(links=[{"url": f"{media}/lien"}])]
    provider = catalog_provider(tmp_path, catalog)
    bridge = await bridge_factory([provider], **rdt_settings(rdt))
    from ddl_bridge.sdk import Resolution, ResolutionState

    state = {"value": Resolution(state=ResolutionState.HOSTER_LINK, url=LINK)}

    async def resolve(rel, candidate):
        return state["value"]

    instance = bridge.services.registry.get("catalogue")
    monkeypatch.setattr(instance.provider, "resolve", resolve)
    notices = []

    async def notify(title):
        notices.append(title)

    bridge.services.delivery.notify = notify
    rdt.add_file(await grab(bridge))
    state["value"] = Resolution(state=ResolutionState.INTERACTION_REQUIRED)
    assert await process(bridge) == "waiting_user"
    assert await process(bridge) == "waiting_user"
    delivery = only(bridge.services.delivery)
    assert delivery.detail == "interaction_required"
    assert len(notices) == 1 and "http" not in notices[0]
    assert rdt.link_posts == []
    # La saisie manuelle dans RDT est ensuite réconciliée, sans renvoi.
    next(iter(rdt.items.values()))["downloads"] = [{"path": "saisie-manuelle"}]
    assert await process(bridge) == "submitted"
    assert rdt.link_posts == []


async def test_delivery_disabled_by_default(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], demo=False)
    rdt.add_file(await grab(bridge))
    assert bridge.services.rdt is None
    assert await process(bridge) == "pending"
    assert rdt.calls == []


async def test_unsupported_debrid_refuses_grab(bridge_factory, tmp_path):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [release()])], rdt_debrid_provider="torbox", demo=False
    )
    (item,) = await bridge.items(t="movie", imdbid="tt0000001")  # la recherche reste
    response = await bridge.nzb(item)
    assert b'code="900"' in response.content
    assert bridge.services.delivery.list() == []


async def test_multipart_needs_every_part_and_one_edition(bridge_factory, tmp_path, rdt):
    def part(host, n, total=2):
        return {
            "url": f"https://{host}/Film.part{n}.rar",
            "package": host,
            "part": n,
            "parts_total": total,
        }

    links = [part("rapidgator.net", 1), part("1fichier.com", 1), part("1fichier.com", 2)]
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [release(links=links)])], **rdt_settings(rdt)
    )
    rdt.add_file(await grab(bridge))
    assert await process(bridge) == "submitted"
    assert rdt.link_posts[0]["links"].split("\n") == [
        "https://1fichier.com/Film.part1.rar",
        "https://1fichier.com/Film.part2.rar",
    ]


async def test_incomplete_multipart_is_not_offered(bridge_factory, tmp_path):
    links = [{"url": "https://1fichier.com/Film.part2.rar", "package": "x", "part": 2}]
    bridge = await bridge_factory([catalog_provider(tmp_path, [release(links=links)])], demo=False)
    assert await bridge.items(t="movie", imdbid="tt0000001") == []


async def test_direct_http_is_not_offered_to_arr(bridge_factory, tmp_path, media):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [release(links=[{"url": f"{media}/media/a.mp4"}])])],
        demo=False,
    )
    assert await bridge.items(t="movie", imdbid="tt0000001") == []


async def test_new_grab_rearms_without_resending_to_the_same_task(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(bridge))
    post = only(bridge.services.delivery).post_url
    await process(bridge)
    before = bridge.services.delivery.get(post)
    await grab(bridge)
    # La tâche est relue : seule une tâche neuve pourrait recevoir des liens.
    assert only(bridge.services.delivery).state == "pending"
    assert only(bridge.services.delivery).send_state == "accepted"
    assert await process(bridge) == "submitted"
    assert len(rdt.link_posts) == 1
    assert only(bridge.services.delivery).deadline_at >= before.deadline_at > time.time()
