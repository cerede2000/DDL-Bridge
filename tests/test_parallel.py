"""Sources en parallèle : isolation des erreurs, échéance commune, partage des
appels (données synthétiques)."""

from __future__ import annotations

import asyncio
import time

from conftest import catalog_provider
from ddl_bridge.profiles import Profile
from test_search import entry, movie, names

FILM = movie("Film", 2020)


async def build(bridge_factory, tmp_path, count=3, **settings):
    providers = [
        catalog_provider(
            tmp_path, [entry(f"r{i}", f"Film.2020.FRENCH.{quality}.WEB")], name=f"source{i}"
        )
        for i, quality in enumerate(("2160p", "1080p", "720p")[:count])
    ]
    return (await bridge_factory(providers, **settings)).services


def provider(services, name: str):
    return services.registry.get(name).provider


def delayed(services, name: str, seconds: float) -> list:
    """La source répond après ``seconds`` ; rend la liste des appels reçus."""
    original, calls = provider(services, name).search, []

    async def search(query):
        calls.append(query)
        await asyncio.sleep(seconds)
        return await original(query)

    provider(services, name).search = search
    return calls


def errors(result) -> dict:
    return {r.provider: r.error for r in result.reports}


async def test_one_raises_one_is_late_one_answers(bridge_factory, tmp_path):
    services = await build(bridge_factory, tmp_path, search_budget_seconds=0.4)

    def unreadable():  # hors de l'appel à la source : un secret illisible
        raise PermissionError("secret")

    services.registry.get("source0").secrets = unreadable
    delayed(services, "source1", 5)
    result = await services.engine.search(Profile(), FILM)
    assert result.partial and names(result) == ["Film.2020.FRENCH.720p.WEB"]
    assert errors(result) == {
        "source0": "PermissionError",
        "source1": "delai_depasse",
        "source2": "",
    }
    assert {r.provider: r.ok for r in result.reports}["source2"]
    # Rien d'un échec n'est gardé comme « rien trouvé ».
    assert not (await services.engine.search(Profile(), FILM)).cached


async def test_the_deadline_holds_even_if_a_source_refuses_to_stop(
    bridge_factory, tmp_path, monkeypatch
):
    monkeypatch.setattr("ddl_bridge.search.engine.CANCEL_GRACE", 0.2)
    monkeypatch.setattr("ddl_bridge.aio.CANCEL_GRACE", 0.2)
    services = await build(bridge_factory, tmp_path, 2, search_budget_seconds=0.3)
    release = asyncio.Event()

    async def stubborn(query):
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue  # un greffon qui avale l'interruption
        return []

    provider(services, "source1").search = stubborn
    started = time.monotonic()
    result = await services.engine.search(Profile(), FILM)
    assert time.monotonic() - started < 2
    assert names(result) == ["Film.2020.FRENCH.2160p.WEB"]
    # La source est jugée à son délai : le coupe-circuit apprend son échec.
    assert errors(result)["source1"] == "delai_depasse"
    assert services.engine.breaker.state("source1")["last_failure_kind"] == "timeout"
    release.set()
    await asyncio.sleep(0.05)


async def test_the_common_deadline_covers_a_stuck_engine_step(
    bridge_factory, tmp_path, monkeypatch
):
    services = await build(bridge_factory, tmp_path, 2, search_budget_seconds=0.2)
    original = services.engine.provider_results

    async def stuck(instance, query, **options):
        if instance.id == "source1":
            await asyncio.sleep(60)
        return await original(instance, query, **options)

    monkeypatch.setattr(services.engine, "provider_results", stuck)
    result = await services.engine.search(Profile(), FILM)
    assert errors(result)["source1"] == "delai_global_depasse"
    assert {r.provider: r.status for r in result.reports}["source1"] == "timeout"
    assert names(result) == ["Film.2020.FRENCH.2160p.WEB"]


async def test_a_slow_source_is_waited_for_when_the_budget_allows_it(bridge_factory, tmp_path):
    services = await build(bridge_factory, tmp_path, 2, search_budget_seconds=5)
    delayed(services, "source1", 0.4)
    result = await services.engine.search(Profile(), FILM)
    assert not result.partial and len(result.groups) == 2


async def test_an_abandoned_search_leaves_no_task_behind(bridge_factory, tmp_path):
    services = await build(bridge_factory, tmp_path, 2)
    stopped = []

    async def forever(query):
        try:
            await asyncio.sleep(60)
        finally:
            stopped.append(True)

    provider(services, "source1").search = forever
    before = asyncio.all_tasks()
    search = asyncio.create_task(services.engine.search(Profile(), FILM))
    await asyncio.sleep(0.1)
    search.cancel()
    await asyncio.gather(search, return_exceptions=True)
    assert stopped == [True]
    assert not len(services.engine._flights)
    assert not [t for t in asyncio.all_tasks() - before if not t.done()]


async def test_one_requester_leaving_does_not_restart_the_call(bridge_factory, tmp_path):
    services = await build(bridge_factory, tmp_path, 1)
    calls = delayed(services, "source0", 0.3)
    first = asyncio.create_task(services.engine.search(Profile(), FILM))
    second = asyncio.create_task(services.engine.search(Profile(), FILM))
    await asyncio.sleep(0.1)
    first.cancel()
    assert names(await second) == ["Film.2020.FRENCH.2160p.WEB"]
    assert len(calls) == 1


async def found(services):
    item = (await services.engine.search(Profile(), FILM)).groups[0].primary
    return item, (await services.resolver.candidates(item))[0]


def counted(services, method: str, seconds: float = 0.2) -> list:
    target = provider(services, "source0")
    original, calls = getattr(target, method), []

    async def call(*args):
        calls.append(args)
        await asyncio.sleep(seconds)
        return await original(*args)

    setattr(target, method, call)
    return calls


async def test_simultaneous_resolutions_of_one_link_call_once(bridge_factory, tmp_path):
    services = await build(bridge_factory, tmp_path, 1)
    item, candidate = await found(services)
    calls = counted(services, "resolve")
    resolver = services.resolver
    first = asyncio.create_task(resolver.resolve(item, candidate, fresh=True))
    second = asyncio.create_task(resolver.resolve(item, candidate, fresh=True))
    third = asyncio.create_task(resolver.resolve(item, candidate, fresh=True))
    await asyncio.sleep(0.05)
    first.cancel()
    assert await second == await third
    assert len(calls) == 1
    # Une autre adresse temporaire est une autre question.
    other = candidate.model_copy(update={"url": "https://1fichier.com/?autre"})
    await asyncio.gather(
        resolver.resolve(item, candidate, fresh=True),
        resolver.resolve(item, other, fresh=True),
    )
    assert len(calls) == 3


async def test_links_just_obtained_count_as_known(bridge_factory, tmp_path):
    services = await build(bridge_factory, tmp_path, 1)
    item, _ = await found(services)
    assert services.resolver.known(item)


async def test_links_of_the_previous_configuration_are_not_served_again(bridge_factory, tmp_path):
    services = await build(bridge_factory, tmp_path, 1)
    item, _ = await found(services)
    calls = counted(services, "get_links", 0)
    await services.resolver.candidates(item)
    assert not calls  # déjà connus
    instance = services.registry.get("source0")
    instance.fingerprint = "rechargee"  # ce que change un rechargement
    await services.resolver.candidates(item)
    assert len(calls) == 1


async def test_a_joined_search_counts_like_a_cached_one(bridge_factory, tmp_path):
    services = await build(bridge_factory, tmp_path, 1)
    delayed(services, "source0", 0.2)
    first, second = await asyncio.gather(
        services.engine.search(Profile(), FILM), services.engine.search(Profile(), FILM)
    )
    assert sorted((first.cached, second.cached)) == [False, True]
    metrics = services.engine.metrics.provider("source0")
    assert (metrics.cache_misses, metrics.cache_hits) == (1, 1)
