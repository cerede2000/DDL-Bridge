"""Audit post-0.2.0 : un diagnostic n'entre dans aucune sortie opérationnelle."""

from __future__ import annotations

import asyncio

from conftest import catalog_provider

KEY = {"X-Api-Key": "admin-key"}
TABLES = ("releases", "posts", "deliveries", "resolutions", "observed", "provider_cache")


def film(ident: str, name: str | None = None) -> dict:
    name = name or f"Film.2020.FRENCH.1080p.WEB-DL.x264-{ident.upper()}"
    return {"id": ident, "name": name, "links": [{"url": f"https://1fichier.com/?{ident}"}]}


async def diagnose(bridge, **body) -> dict:
    response = await bridge.client.post(
        "/admin/api/search", json={"kind": "movie", "query": "Film", **body}, headers=KEY
    )
    assert response.status_code == 200, response.text
    return response.json()


async def feed(bridge) -> list[str]:
    return [i.findtext("guid") for i in await bridge.items(t="search")]


def state(bridge) -> dict:
    db = bridge.services.db
    found = {t: [tuple(r) for r in db.fetchall(f"SELECT * FROM {t} ORDER BY 1, 2")] for t in TABLES}
    return found


def source(bridge):
    return bridge.services.registry.instances["source"].provider


def counting(bridge) -> list:
    calls: list = []
    original = source(bridge).search

    async def search(query):
        calls.append(query)
        return await original(query)

    source(bridge).search = search
    return calls


async def build(bridge_factory, tmp_path, releases, **settings):
    return await bridge_factory([catalog_provider(tmp_path, releases, name="source")], **settings)


async def test_the_feed_and_the_database_are_untouched(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path, [film("a"), film("b")])
    calls = counting(bridge)
    source(bridge).recent = lambda limit: asyncio.sleep(0, result=[])
    assert await feed(bridge) == []
    before = state(bridge)
    for body in ({}, {"qualify": 5}, {"refresh": True, "qualify": 5}):
        report = await diagnose(bridge, **body)
        assert [g["published"] for g in report["groups"]] == [False, False]
    assert [g["qualification"]["status"] for g in report["groups"]] == ["utilisable"] * 2
    assert state(bridge) == before
    assert await feed(bridge) == []
    assert not bridge.services.delivery.list()
    # Le cache propre au diagnostic a servi le deuxième passage, pas le forcé.
    assert len(calls) == 2
    metrics = bridge.services.engine.metrics.provider("source")
    assert (metrics.searches, metrics.cache_misses, metrics.cache_hits) == (0, 0, 0)
    assert (metrics.diagnostic_searches, metrics.diagnostic_cache_hits) == (2, 1)
    assert metrics.raw_results == 0


async def test_an_operational_search_afterwards_publishes_as_usual(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path, [film("a")])
    source(bridge).recent = lambda limit: asyncio.sleep(0, result=[])
    seen = (await diagnose(bridge))["groups"][0]["id"]
    calls = counting(bridge)
    (item,) = await bridge.items(t="movie", q="Film")
    # La source est interrogée à nouveau : rien du diagnostic n'a été repris.
    assert len(calls) == 1 and item.findtext("guid") == f"ddlb-{seen}"
    assert await feed(bridge) == [f"ddlb-{seen}"]
    cached = await diagnose(bridge)
    assert cached["providers"][0]["cached"] is True and len(calls) == 1
    assert cached["groups"][0]["published"] is True


async def test_existing_editions_deliveries_and_nzb_are_left_alone(bridge_factory, tmp_path, rdt):
    releases = [{**film("a"), "size": 1_000_000_000}]
    bridge = await build(
        bridge_factory,
        tmp_path,
        releases,
        rdt_url=rdt.url,
        rdt_username="bridge",
        rdt_password=rdt.password,
    )
    (item,) = await bridge.items(t="movie", q="Film")
    assert (await bridge.nzb(item)).status_code == 200
    guid = item.findtext("guid")
    before, writes = state(bridge), [c for c in rdt.calls if c.startswith("POST")]
    # La source remplace le fichier sous la même référence.
    catalog_provider(tmp_path, [{**film("a"), "size": 5_000_000_000}], name="source")
    report = await diagnose(bridge, refresh=True, qualify=5)
    assert report["groups"][0]["id"] != guid.removeprefix("ddlb-")
    assert report["groups"][0]["published"] is False
    assert state(bridge) == before
    assert [c for c in rdt.calls if c.startswith("POST")] == writes
    assert bridge.services.engine.load(guid.removeprefix("ddlb-")).superseded is False


async def test_concurrent_searches_do_not_share_a_preview(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path, [film("a")])
    calls: list = []
    gate = asyncio.Event()
    original = source(bridge).search

    async def search(query):
        calls.append(query)
        await gate.wait()
        return await original(query)

    source(bridge).search = search
    preview = asyncio.create_task(diagnose(bridge))
    await asyncio.sleep(0.05)
    real = asyncio.create_task(bridge.items(t="movie", q="Film"))
    await asyncio.sleep(0.05)
    gate.set()
    report, items = await asyncio.gather(preview, real)
    assert len(calls) == 2 and len(items) == 1 and report["groups_total"] == 1
    assert bridge.services.db.count("SELECT COUNT(*) FROM releases") == 1
    assert bridge.services.db.count("SELECT COUNT(*) FROM provider_cache") == 1


async def test_a_provider_test_publishes_nothing(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path, [film("a")])
    before = state(bridge)
    response = await bridge.client.post(
        "/admin/api/providers/source/test", json={"title": "Film"}, headers=KEY
    )
    assert response.json()["search"]["releases"] == 1
    assert state(bridge) == before
    assert bridge.services.engine.metrics.provider("source").searches == 0
