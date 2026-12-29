"""0.2.3 : trois clients Newznab devant la même pagination.

A : client standard, avance de sa taille de page jusqu'au total annoncé, ignore
les en-têtes propres au bridge. B : la boucle de Sonarr et Radarr derrière
Prowlarr, telle que lue dans leur code (``docs/upstream.md``). C : suit
``X-DDL-Next-Offset``.
"""

from __future__ import annotations

import asyncio
from xml.etree import ElementTree as ET

import pytest

from conftest import NS, catalog_provider
from ddl_bridge.config_reload import snapshot
from ddl_bridge.sdk import Resolution, ResolutionState
from test_pagination_stable import interrupt

NEWZNAB_ATTR = f"{NS}attr"


def films(count: int, source: str = "catalogue", resolution: str = "1080p") -> list[dict]:
    return [
        {
            "id": f"{source}{n:03d}",
            "name": f"Film.2020.FRENCH.{resolution}.WEB-DL.x264-{source.upper()}{n:03d}",
            "links": [{"url": f"https://1fichier.com/?{source}{n:03d}"}],
        }
        for n in range(count)
    ]


async def build(bridge_factory, tmp_path, monkeypatch, count=60, providers=None, **settings):
    bridge = await bridge_factory(
        providers or [catalog_provider(tmp_path, films(count))],
        max_qualify=1000,
        **settings,
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", 3600)
    return bridge


async def request(bridge, offset=0, limit=20, **extra):
    params = {"apikey": "nzb-key", "t": "movie", "q": "Film", **extra}
    params |= {"offset": offset, "limit": limit}
    response = await bridge.client.get("/api", params=params)
    assert response.status_code == 200
    root = ET.fromstring(response.content)
    assert root.tag == "rss"
    items = root.findall("channel/item")
    total = int(root.find(f"channel/{NS}response").get("total"))
    return [i.findtext("guid") for i in items], total, response, items


async def client_standard(bridge, limit=20) -> list[str]:
    seen, offset = [], 0
    for _ in range(100):
        guids, total, _, _ = await request(bridge, offset, limit)
        seen += guids
        offset += limit
        if offset >= total:
            return seen
    raise AssertionError("pagination sans fin")


async def page_size(bridge) -> int:
    """Comme Radarr : taille par défaut, bornée par ``min(100, max)`` et ``max``."""
    response = await bridge.client.get("/api", params={"apikey": "nzb-key", "t": "caps"})
    limits = ET.fromstring(response.content).find("limits")
    default, maximum = int(limits.get("default")), int(limits.get("max"))
    return min(max(default, min(100, maximum)), maximum)


def kept_by_prowlarr(item: ET.Element) -> bool:
    """Titre, taille et catégorie exigés hors recherche interactive."""
    size = item.find("enclosure").get("length")
    return bool(item.findtext("title")) and size is not None and item.find("category") is not None


async def client_arr(bridge) -> list[str]:
    size = await page_size(bridge)
    seen: list[str] = []
    for number in range(30):
        guids, _, _, items = await request(bridge, number * size, size)
        page = [g for g, item in zip(guids, items, strict=True) if kept_by_prowlarr(item)]
        seen += page
        if len(page) < size or len(seen) >= 1000:
            break
    return list(dict.fromkeys(seen))  # DistinctBy(Guid)


async def client_enriched(bridge, limit=20) -> list[str]:
    seen, offset = [], 0
    for _ in range(100):
        guids, _, response, _ = await request(bridge, offset, limit)
        seen += guids
        following = response.headers.get("X-DDL-Next-Offset")
        if following is None:
            if response.headers["X-DDL-Qualification-Status"] == "timeout":
                continue
            return seen
        offset = int(following)
    raise AssertionError("pagination sans fin")


CLIENTS = {"standard": client_standard, "arr": client_arr, "enrichi": client_enriched}


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("count", [0, 1, 19, 20, 21, 50, 51, 150, 320])
async def test_every_client_receives_every_publication_once(
    bridge_factory, tmp_path, monkeypatch, client, count
):
    bridge = await build(bridge_factory, tmp_path, monkeypatch, count)
    seen = await CLIENTS[client](bridge)
    assert len(seen) == len(set(seen)) == count


async def test_the_advertised_page_is_the_one_sonarr_and_radarr_will_ask(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await build(bridge_factory, tmp_path, monkeypatch, 120)
    assert await page_size(bridge) == 50
    # L'interface de Prowlarr demande toujours 100 puis avance de 100.
    first, total, _, _ = await request(bridge, 0, 100)
    second, _, _, _ = await request(bridge, 100, 100)
    assert (len(first), len(second), total) == (100, 20, 120)
    assert len(set(first + second)) == 120


# -- la reproduction de l'audit : 60 publications, première page coupée à 8 --


async def interrupted_after(bridge_factory, tmp_path, monkeypatch, verified, count=60):
    bridge = await build(bridge_factory, tmp_path, monkeypatch, count)
    interrupt(bridge, monkeypatch, cuts=(verified + 1,))
    return bridge


async def test_first_page_of_eight_a_client_following_the_header_gets_everything(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await interrupted_after(bridge_factory, tmp_path, monkeypatch, 8)
    seen = await client_enriched(bridge)
    assert len(seen) == len(set(seen)) == 60


async def test_first_page_of_eight_bounds_what_a_fixed_step_client_can_get(
    bridge_factory, tmp_path, monkeypatch
):
    """Limite du protocole, documentée (D49) : un client qui avance de 20 et
    s'arrête au total ne fait que trois demandes, dont la première n'a rendu que
    huit versions. Rien n'est dupliqué, rien n'est sauté au milieu."""
    bridge = await interrupted_after(bridge_factory, tmp_path, monkeypatch, 8)
    seen = await client_standard(bridge)
    assert len(seen) == len(set(seen)) == 48
    # La même recherche relancée profite des verdicts acquis : elle est complète.
    again = await client_standard(bridge)
    assert len(again) == len(set(again)) == 60
    assert again[:48] == seen


async def test_a_blocked_source_no_longer_shortens_the_first_page(
    bridge_factory, tmp_path, monkeypatch
):
    """Le même scénario avec sa cause réelle : une source qui ne répond pas."""
    providers = [
        catalog_provider(tmp_path, films(12, "lente", "2160p"), name="lente"),
        catalog_provider(tmp_path, films(60, "saine"), name="saine"),
    ]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, providers=providers)
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", 2.0)

    async def hang(release):
        await asyncio.sleep(30)

    bridge.services.registry.instances["lente"].provider.get_links = hang
    for client in (client_standard, client_arr):
        bridge.services.resolver.forget_failures("lente")
        seen = await client(bridge)
        assert len(seen) == len(set(seen)) == 60


@pytest.mark.parametrize("cuts", [(1,), (9,), (21,), (45,), (60,), (1, 30), (5, 12, 40)])
async def test_interruptions_lose_nothing_for_a_client_that_follows(
    bridge_factory, tmp_path, monkeypatch, cuts
):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    interrupt(bridge, monkeypatch, cuts)
    seen = await client_enriched(bridge)
    assert len(seen) == len(set(seen)) == 60


async def test_an_old_page_asked_after_a_new_search(bridge_factory, tmp_path, monkeypatch):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    first, *_ = await request(bridge, 0)
    second, *_ = await request(bridge, 20)
    again, *_ = await request(bridge, 0)
    old, *_ = await request(bridge, 20)
    assert (again, old) == (first, second)
    # Même page plusieurs fois, et pages simultanées : réponses identiques.
    answers = await asyncio.gather(*(request(bridge, 20) for _ in range(4)))
    assert all(a[0] == second for a in answers)
    pages = await asyncio.gather(request(bridge, 0), request(bridge, 20), request(bridge, 40))
    assert len({g for p in pages for g in p[0]}) == 60


async def test_the_page_size_may_change_between_requests(bridge_factory, tmp_path, monkeypatch):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    first, *_ = await request(bridge, 0, 20)
    rest, total, _, _ = await request(bridge, 20, 50)
    assert len(rest) == 40 and total == 60
    assert not set(first) & set(rest)


async def test_dead_publications_in_the_first_positions_leave_no_hole(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await build(bridge_factory, tmp_path, monkeypatch, 90)
    provider = bridge.services.registry.instances["catalogue"].provider
    original = provider.resolve

    async def resolve(release, candidate):
        if int(candidate.url[-3:]) % 3 == 0:
            return Resolution(state=ResolutionState.UNAVAILABLE)
        return await original(release, candidate)

    provider.resolve = resolve
    for client in CLIENTS.values():
        seen = await client(bridge)
        assert len(seen) == len(set(seen)) == 60


async def test_publications_rejected_before_verification_are_never_announced(
    bridge_factory, tmp_path, monkeypatch
):
    providers = [catalog_provider(tmp_path, films(30) + films(10, "cam", "480p"), name="catalogue")]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, providers=providers)
    config = bridge.services.settings.config_dir
    config.mkdir(parents=True, exist_ok=True)
    (config / "profiles.yaml").write_text(
        "profiles:\n  default: {resolutions: ['1080p']}\n", encoding="utf-8"
    )
    assert await bridge.services.reload_configuration(snapshot(config))
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", 3600)
    _, total, _, _ = await request(bridge)
    assert total == 30 and len(await client_standard(bridge)) == 30


async def test_a_source_temporarily_down_comes_back_on_a_later_page(
    bridge_factory, tmp_path, monkeypatch
):
    providers = [
        catalog_provider(tmp_path, films(5, "panne", "2160p"), name="panne"),
        catalog_provider(tmp_path, films(40, "saine"), name="saine"),
    ]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, providers=providers)
    provider = bridge.services.registry.instances["panne"].provider
    original = provider.get_links

    async def down(release):
        raise OSError("503")

    provider.get_links = down
    first, total, response, _ = await request(bridge, 0)
    assert len(first) == 20 and total == 45
    assert response.headers["X-DDL-Total-Exact"] == "false"
    provider.get_links = original
    bridge.services.resolver.forget_failures("panne")
    second, _, _, _ = await request(bridge, 20)
    third, _, _, _ = await request(bridge, 40)
    seen = first + second + third
    assert len(seen) == len(set(seen)) == 45


async def test_a_profile_change_between_two_pages_starts_over_without_error(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    await request(bridge, 0)
    config = bridge.services.settings.config_dir
    config.mkdir(parents=True, exist_ok=True)
    (config / "profiles.yaml").write_text(
        "profiles:\n  default: {max_results: 30}\n", encoding="utf-8"
    )
    assert await bridge.services.reload_configuration(snapshot(config))
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", 3600)
    second, total, _, _ = await request(bridge, 20)
    assert total == 30 and len(second) == 10


async def test_an_expired_cursor_falls_back_to_the_offset(bridge_factory, tmp_path, monkeypatch):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    first, *_ = await request(bridge, 0)
    second, *_ = await request(bridge, 20)
    bridge.services.db.execute("DELETE FROM kv WHERE key LIKE 'page:%'")
    again, total, _, _ = await request(bridge, 20)
    assert again == second and total == 60 and not set(first) & set(again)


async def test_unrelated_searches_do_not_share_a_cursor(bridge_factory, tmp_path, monkeypatch):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    first, *_ = await request(bridge, 0)
    await request(bridge, 0, q="Film 2020")
    await request(bridge, 0, cat="2040")
    second, *_ = await request(bridge, 20)
    assert len(second) == 20 and not set(first) & set(second)


async def test_a_grab_after_pagination_keeps_the_same_nzb(bridge_factory, tmp_path, monkeypatch):
    """La pagination ne change ni le GUID, ni le NZB, ni le nombre de remises."""
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    _, _, _, items = await request(bridge, 0)
    url = items[0].find("enclosure").get("url")
    path = "/" + url.split("://", 1)[1].split("/", 1)[1]
    before = (await bridge.client.get(path)).content
    await client_standard(bridge)
    await client_arr(bridge)
    after = (await bridge.client.get(path)).content
    assert before == after and len(bridge.services.delivery.list()) == 1


async def test_overlapping_first_pages_keep_the_shorter_continuation(
    bridge_factory, tmp_path, monkeypatch
):
    """Deux demandes simultanées, l'une coupée : la suite notée ne saute rien
    pour celle qui a reçu le moins."""
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    interrupt(bridge, monkeypatch, cuts=(9,))
    pages = await asyncio.gather(request(bridge, 0), request(bridge, 0))
    shortest = min((p[0] for p in pages), key=len)
    following, *_ = await request(bridge, 20)
    assert set(shortest) | set(following) >= set(max((p[0] for p in pages), key=len))
