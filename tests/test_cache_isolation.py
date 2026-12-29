"""0.2.2 : ce qu'une recherche modifie ne suit pas les réponses gardées ou partagées."""

from __future__ import annotations

import asyncio

from conftest import catalog_provider
from ddl_bridge.sdk import ResolutionState
from ddl_bridge.sdk.contracts import SearchQuery
from ddl_bridge.search.engine import supersede

KEY = {"X-Api-Key": "admin-key"}


def film(ident: str = "a") -> dict:
    return {
        "id": ident,
        "name": f"Film.2020.FRENCH.1080p.WEB-DL.x264-{ident.upper()}",
        "size": "2 GB",
        "links": [{"url": f"https://1fichier.com/?{ident}"}],
    }


async def build(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, [film()], name="source")])
    instance = bridge.services.registry.instances["source"]
    instance.provider.recent = lambda limit: asyncio.sleep(0, result=[])
    return bridge, instance


def gated(instance) -> tuple[asyncio.Event, list]:
    """Retient la réponse de la source, pour que des demandes s'y joignent."""
    gate, calls = asyncio.Event(), []
    original = instance.provider.search

    async def search(query):
        calls.append(query)
        await gate.wait()
        return await original(query)

    instance.provider.search = search
    return gate, calls


async def diagnose(bridge, **body) -> dict:
    response = await bridge.client.post(
        "/admin/api/search",
        json={"kind": "movie", "query": "Film", "qualify": 5, **body},
        headers=KEY,
    )
    assert response.status_code == 200, response.text
    return response.json()


def verdicts(report: dict) -> list[str]:
    return [g["qualification"]["status"] for g in report["groups"]]


async def test_the_first_answer_and_the_kept_one_are_apart(bridge_factory, tmp_path):
    bridge, instance = await build(bridge_factory, tmp_path)
    engine, query = bridge.services.engine, SearchQuery(text="Film")
    first = await engine.provider_results(instance, query, publish=False)
    first.items[0].superseded = True
    kept = await engine.provider_results(instance, query, publish=False)
    assert kept.report.cached and not kept.items[0].superseded
    kept.items[0].superseded = True
    again = await engine.provider_results(instance, query, publish=False)
    assert not again.items[0].superseded
    assert len({id(first.items[0]), id(kept.items[0]), id(again.items[0])}) == 3


async def test_a_version_found_unusable_comes_back_from_the_cache(bridge_factory, tmp_path):
    bridge, instance = await build(bridge_factory, tmp_path)
    original = instance.provider.get_links

    async def replaced(release):  # la source sert soudain un autre fichier
        return [c.model_copy(update={"size": 9_000_000_000}) for c in await original(release)]

    instance.provider.get_links = replaced
    assert verdicts(await diagnose(bridge)) == ["inutilisable"]
    instance.provider.get_links = original
    report = await diagnose(bridge)
    assert report["providers"][0]["cached"] is True
    assert verdicts(report) == ["utilisable"]
    assert await bridge.items(t="search") == []
    assert not bridge.services.db.fetchall("SELECT id FROM releases")


async def test_joiners_of_a_diagnostic_get_their_own_objects(bridge_factory, tmp_path):
    bridge, instance = await build(bridge_factory, tmp_path)
    gate, calls = gated(instance)
    engine, query = bridge.services.engine, SearchQuery(text="Film")

    async def ask():
        result = await engine.provider_results(instance, query, publish=False, refresh=True)
        seen = result.items[0].superseded
        result.items[0].superseded = True
        return seen, result.items[0]

    waiting = [asyncio.create_task(ask()) for _ in range(4)]
    await asyncio.sleep(0.05)
    gate.set()
    answers = await asyncio.gather(*waiting)
    assert len(calls) == 1
    assert [seen for seen, _ in answers] == [False] * 4
    assert len({id(item) for _, item in answers}) == 4


async def test_joiners_of_a_search_get_their_own_objects(bridge_factory, tmp_path):
    bridge, instance = await build(bridge_factory, tmp_path)
    gate, calls = gated(instance)
    engine, query = bridge.services.engine, SearchQuery(text="Film")
    waiting = [
        asyncio.create_task(engine.provider_results(instance, query, refresh=True))
        for _ in range(3)
    ]
    await asyncio.sleep(0.05)
    gate.set()
    results = await asyncio.gather(*waiting)
    assert len(calls) == 1
    assert len({id(r.items[0]) for r in results}) == 3


async def test_diagnostic_and_search_at_the_same_time(bridge_factory, tmp_path):
    bridge, instance = await build(bridge_factory, tmp_path)
    gate, calls = gated(instance)
    original = instance.provider.get_links

    async def replaced(release):
        return [c.model_copy(update={"size": 9_000_000_000}) for c in await original(release)]

    diagnostic = asyncio.create_task(diagnose(bridge, qualify=0))
    search = asyncio.create_task(bridge.titles(t="movie", q="Film"))
    await asyncio.sleep(0.05)
    gate.set()
    report, titles = await asyncio.gather(diagnostic, search)
    assert len(calls) == 2 and len(titles) == 1 and len(report["groups"]) == 1
    instance.provider.get_links = replaced
    bridge.services.resolver._links.clear()
    bridge.services.db.execute("DELETE FROM resolutions")
    bridge.services.db.execute("DELETE FROM observed")
    before = [tuple(r) for r in bridge.services.db.fetchall("SELECT * FROM releases")]
    assert verdicts(await diagnose(bridge)) == ["inutilisable"]
    assert [tuple(r) for r in bridge.services.db.fetchall("SELECT * FROM releases")] == before
    instance.provider.get_links = original
    assert len(await bridge.items(t="search")) == 1


async def test_a_retirement_is_seen_by_the_other_copies(bridge_factory, tmp_path):
    """Chaque demande a son objet : le retrait se lit alors en base."""
    bridge, instance = await build(bridge_factory, tmp_path)
    engine, query = bridge.services.engine, SearchQuery(text="Film")
    first = await engine.provider_results(instance, query)
    second = await engine.provider_results(instance, query)
    supersede(bridge.services.db, first.items[0].id)
    assert not second.items[0].superseded
    result = await bridge.services.resolver.qualify(
        second.items, frozenset({ResolutionState.HOSTER_LINK})
    )
    assert not result.usable
