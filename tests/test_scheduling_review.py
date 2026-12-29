"""0.2.3 : les défauts relevés par les deux revues contradictoires, un test chacun."""

from __future__ import annotations

import asyncio
import collections
import time

import pytest

from conftest import catalog_provider
from ddl_bridge.net.http import FetchError, RateLimited, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.resolve import schedule
from ddl_bridge.sdk import Resolution, ResolutionState
from test_pagination_clients import build as build_paged
from test_pagination_clients import request
from test_scheduling import TOKEN, build, delay, hang, pending, provider, releases, search


def mirrors(source: str) -> list[dict]:
    """La même édition chez chaque source : un seul groupe."""
    return [
        {
            "id": f"{source}-same",
            "name": "Film.2020.FRENCH.1080p.WEB-DL.x264-SAME",
            "links": [{"url": f"https://1fichier.com/?{source}same"}],
        }
    ]


def video(source: str, resolution: str, count: int, media: str) -> list[dict]:
    return [
        {
            "id": f"{source}{i}",
            "name": f"Film.2020.FRENCH.{resolution}.WEB-DL.x264-{source.upper()}{i}",
            "links": [{"url": f"{media}/media/{source}{i}.mp4"}],
            "imdb_id": "tt1727587",
        }
        for i in range(count)
    ]


async def streams(bridge):
    response = await bridge.client.get(f"/{TOKEN}/stream/movie/tt1727587.json")
    return response


# 1. huit sources bloquées ou plus n'affament plus les saines ------------------


@pytest.mark.parametrize("blocked, versions", [(8, 2), (15, 2), (16, 2), (20, 3), (40, 2)])
async def test_many_blocked_sources_never_starve_the_healthy_one(
    bridge_factory, tmp_path, monkeypatch, blocked, versions
):
    plan = [(f"bloquee{n}", "2160p", versions) for n in range(blocked)]
    plan.append(("saine", "1080p", 10))
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=2.0)
    for n in range(blocked):
        hang(bridge, f"bloquee{n}")
    delay(bridge, "saine", 0.01)
    names, _headers, elapsed = await search(bridge)
    assert sorted(names) == sorted(f"SAINE{n}" for n in range(10))
    assert elapsed < 2.5
    assert not pending()


# 2. une échéance déjà atteinte ne se reprogramme pas ---------------------------


async def test_a_cut_still_unwinding_does_not_break_the_request(
    bridge_factory, tmp_path, monkeypatch
):
    """Plus de sources que de places : le miroir d'une source coupée, encore en
    train de rendre la main, est résolu entre-temps."""
    monkeypatch.setattr(schedule, "SLOTS", 2)
    providers = [
        catalog_provider(tmp_path, releases("b", "2160p") + mirrors("b"), name="b"),
        catalog_provider(tmp_path, mirrors("a"), name="a"),
        catalog_provider(tmp_path, releases("x", "720p"), name="x"),
        catalog_provider(tmp_path, releases("y", "720p"), name="y"),
    ]
    bridge = await bridge_factory(providers)
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", 2.0)

    async def slow_close(release):
        try:
            await asyncio.sleep(30)
        finally:
            await asyncio.sleep(0.2)

    original = provider(bridge, "b").get_links

    async def mirror(release):
        await asyncio.sleep(0.75 if "SAME" in release.name else 0.3)
        return await original(release)

    provider(bridge, "a").get_links = slow_close
    provider(bridge, "b").get_links = mirror
    names, _headers, _elapsed = await search(bridge)
    assert "SAME" in names
    assert not pending()


# 3. attendre le quota du domaine n'est pas une panne ---------------------------


async def held_quota(bridge, name: str):
    """La source ne fait qu'attendre une place réseau tenue par d'autres."""
    limiter = bridge.services.limiter
    client = SafeHttp(HostPolicy(("127.0.0.1",), frozenset({"127.0.0.1"})), limiter)
    for _ in range(limiter.concurrency):
        await limiter.semaphore("127.0.0.1").acquire()

    async def links(release):
        await client.get("http://127.0.0.1:9/x")
        return []

    provider(bridge, name).get_links = links
    return client


@pytest.mark.parametrize("searches", ["successives", "simultanées"])
async def test_a_source_waiting_for_the_quota_is_not_paused_by_the_deadline(
    bridge_factory, tmp_path, monkeypatch, searches
):
    plan = [("t", "1080p", 1), ("ok", "720p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=0.8)
    client = await held_quota(bridge, "t")
    if searches == "successives":
        for _ in range(3):
            await search(bridge)
    else:
        await asyncio.gather(search(bridge), search(bridge), search(bridge))
    assert bridge.services.resolver.circuit("t") == "ferme"
    assert not bridge.services.resolver._stalls and not bridge.services.resolver._failures
    load = bridge.services.last_qualification["newznab"]["qualification"]["providers"]["t"]
    assert load["queued_seconds"] > 0.3
    await client.close()


async def test_a_quota_longer_than_the_source_timeout_is_not_a_failure(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await build(bridge_factory, tmp_path, monkeypatch, [("t", "1080p", 6)], budget=5)
    bridge.services.registry.instances["t"].timeout = 0.3
    client = await held_quota(bridge, "t")
    names, headers, _elapsed = await search(bridge)
    assert names == [] and headers["x-ddl-total-exact"] == "false"
    assert bridge.services.resolver.circuit("t") == "ferme"
    assert not bridge.services.resolver._failures
    await client.close()


# 4. le plafond ne dépend ni de la rapidité ni des autres sources ---------------


async def test_the_cap_of_one_source_is_not_spent_by_a_faster_one(
    bridge_factory, tmp_path, monkeypatch
):
    plan = [("top", "2160p", 10), ("low", "480p", 80)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=10, max_qualify=5)
    delay(bridge, "top", 0.2)
    names, _headers, _elapsed = await search(bridge, limit=10)
    assert sorted(names) == sorted(f"TOP{n}" for n in range(10))


async def test_the_best_ranked_version_is_never_refused_by_the_cap(
    bridge_factory, tmp_path, monkeypatch
):
    plan = [("a", "2160p", 1), ("b", "1080p", 1), ("c", "720p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=5, max_qualify=1)
    names, _headers, _elapsed = await search(bridge, limit=1)
    assert names == ["A0"]


async def test_stremio_keeps_the_slower_better_ranked_source(bridge_factory, tmp_path, media):
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, video("top", "2160p", 10, media), name="top"),
            catalog_provider(tmp_path, video("low", "480p", 60, media), name="low"),
        ]
    )
    delay(bridge, "top", 0.3)
    found = collections.Counter(s["name"] for s in (await streams(bridge)).json()["streams"])
    assert found["DDL Bridge\n2160p"] == 10
    assert sum(found.values()) == 30


# 5. la réponse Stremio reste bornée d'un appel au suivant -----------------------


async def test_stremio_never_grows_past_its_group_limit(bridge_factory, tmp_path, media):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, video("t", "1080p", 90, media), name="t")]
    )
    counts = [len((await streams(bridge)).json()["streams"]) for _ in range(3)]
    assert counts == [30, 30, 30]


# 6. un miroir revenu garde sa chance --------------------------------------------


async def test_a_mirror_back_between_two_pages_is_offered(bridge_factory, tmp_path, monkeypatch):
    def edition(source: str) -> list[dict]:
        return [
            {
                "id": f"{source}{n}",
                "name": f"Film.2020.FRENCH.1080p.WEB-DL.x264-G{n:02d}",
                "links": [{"url": f"https://1fichier.com/?{source}{n:02d}"}],
            }
            for n in range(30)
        ]

    bridge = await build_paged(
        bridge_factory,
        tmp_path,
        monkeypatch,
        providers=[
            catalog_provider(tmp_path, edition("aa"), name="aa"),
            catalog_provider(tmp_path, edition("bb"), name="bb"),
        ],
    )
    first_source, second_source = provider(bridge, "aa"), provider(bridge, "bb")
    original, original_search = first_source.resolve, second_source.search

    async def partly_dead(release, candidate):
        if int(candidate.url[-2:]) < 5:
            return Resolution(state=ResolutionState.UNAVAILABLE)
        return await original(release, candidate)

    async def down(query):
        raise OSError("503")

    first_source.resolve, second_source.search = partly_dead, down
    seen, _total, _response, _items = await request(bridge, 0)
    second_source.search = original_search
    bridge.services.db.execute("DELETE FROM provider_cache")
    bridge.services.db.execute("DELETE FROM search_cache")
    for offset in (20, 40):
        page, _total, _response, _items = await request(bridge, offset)
        seen += page
    assert len(seen) == len(set(seen)) == 30


# 7. l'interruption d'une tâche du plugin n'est pas la nôtre ---------------------


async def test_a_plugin_task_cancelled_inside_a_call_is_a_source_failure(
    bridge_factory, tmp_path, monkeypatch
):
    plan = [("t", "1080p", 6), ("ok", "720p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=3)
    original = provider(bridge, "t").get_links
    calls = 0

    async def shared_task_gone(release):
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise asyncio.CancelledError
        return await original(release)

    provider(bridge, "t").get_links = shared_task_gone
    names, headers, _elapsed = await search(bridge)
    assert len(names) == 5
    assert headers["x-ddl-total-exact"] == "false"
    load = bridge.services.last_qualification["newznab"]["qualification"]["providers"]["t"]
    assert load["verified"] == 6 and load["open_reasons"] == {"echec": 2}


# 8. un appel qui tarde à rendre la main ne retient pas la réponse ---------------


@pytest.mark.parametrize("stage", ["get_links", "resolve"])
async def test_a_plugin_slow_to_stop_does_not_hold_the_answer(
    bridge_factory, tmp_path, monkeypatch, stage
):
    plan = [("t", "1080p", 1), ("ok", "720p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=1)

    async def stubborn(*args):
        try:
            await asyncio.sleep(30)
        finally:
            await asyncio.sleep(3)

    setattr(provider(bridge, "t"), stage, stubborn)
    names, _headers, elapsed = await search(bridge)
    assert names == ["OK0"]
    assert elapsed < 1.7
    for task in list(bridge.services.resolver._lingering):
        task.cancel()
    await asyncio.gather(*bridge.services.resolver._lingering, return_exceptions=True)


# 9. un refus passager ne condamne pas la version pour les pages suivantes -------


async def test_a_temporary_refusal_is_not_recorded_as_dead(bridge_factory, tmp_path, monkeypatch):
    bridge = await build_paged(bridge_factory, tmp_path, monkeypatch, 60)
    source = provider(bridge, "catalogue")
    original = source.resolve

    async def limited(release, candidate):
        if int(candidate.url[-3:]) < 10:
            raise RateLimited(5)
        return await original(release, candidate)

    source.resolve = limited
    seen, total, _response, _items = await request(bridge, 0)
    source.resolve = original
    bridge.services.db.execute("DELETE FROM resolutions")  # le refus mémorisé a expiré
    for offset in range(20, 80, 20):
        page, total, _response, _items = await request(bridge, offset)
        seen += page
    assert total == 60 and len(set(seen)) == 60


# 10. l'ordonnanceur reste léger sur de grands catalogues ------------------------


async def test_many_known_verdicts_do_not_block_the_loop(bridge_factory, tmp_path, monkeypatch):
    bridge = await build_paged(bridge_factory, tmp_path, monkeypatch, 400)
    await request(bridge, 0, 100)
    await request(bridge, 100, 100)
    longest = 0.0

    async def beat():
        nonlocal longest
        while True:
            before = time.monotonic()
            await asyncio.sleep(0.005)
            longest = max(longest, time.monotonic() - before)

    watcher = asyncio.create_task(beat())
    await request(bridge, 100, 100)
    watcher.cancel()
    assert longest < 0.5


# -- seconde revue -------------------------------------------------------------


async def test_dead_versions_do_not_use_up_the_stremio_limit(bridge_factory, tmp_path, media):
    dead = video("top", "2160p", 30, media)
    for version in dead:
        version["links"] = [{"url": f"{media}/absent/{version['id']}.mp4"}]
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, dead, name="top"),
            catalog_provider(tmp_path, video("low", "1080p", 10, media), name="low"),
        ]
    )
    for _ in range(3):
        assert len((await streams(bridge)).json()["streams"]) == 10


async def test_a_source_waiting_behind_itself_is_still_slow(bridge_factory, tmp_path, monkeypatch):
    async def mute(reader, writer):
        await reader.read()

    server = await asyncio.start_server(mute, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/x"
    plan = [("t", "1080p", 1), ("ok", "720p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=3)
    bridge.services.registry.instances["t"].timeout = 0.3
    client = SafeHttp(HostPolicy(("127.0.0.1",), frozenset({"127.0.0.1"})), bridge.services.limiter)

    async def three_at_once(release):
        await asyncio.gather(*(client.get(url) for _ in range(3)))  # le quota en admet 2

    provider(bridge, "t").get_links = three_at_once
    for _ in range(3):
        await search(bridge)
    assert bridge.services.resolver.circuit("t") == "pause_echecs"
    await client.close()
    server.close()


def test_time_queued_behind_its_own_requests_is_not_charged_to_others(monkeypatch):
    from ddl_bridge.net import http

    now = 0.0
    monkeypatch.setattr(http.time, "monotonic", lambda: now)
    clock = http.QueueClock()
    clock.enter()  # attend seule : compté
    now = 1.0
    clock.start()
    clock.leave()
    clock.enter()  # attend derrière sa propre requête : pas compté
    now = 3.0
    assert clock.seconds() == 1.0
    clock.stop()
    now = 4.0
    assert clock.seconds() == 2.0


@pytest.mark.parametrize("status", [502, 504])
async def test_a_gateway_error_is_temporary(bridge_factory, tmp_path, monkeypatch, status):
    bridge = await build_paged(bridge_factory, tmp_path, monkeypatch, 5)
    source = provider(bridge, "catalogue")

    async def gateway(release, candidate):
        return Resolution(state=ResolutionState.UNAVAILABLE, detail=f"http_{status}")

    source.resolve = gateway
    _seen, total, response, _items = await request(bridge, 0)
    assert total == 0 and response.headers["x-ddl-total-exact"] == "false"
    left = bridge.services.db.fetchone("SELECT MAX(expires_at) AS e FROM resolutions")["e"]
    assert left - time.time() <= 61


async def test_temporary_refusals_filling_the_cap_do_not_end_the_search(
    bridge_factory, tmp_path, monkeypatch
):
    plan = [("t", "2160p", 60)]
    versions = releases("t", "2160p", 60) + releases("u", "1080p", 30)
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, versions, name=plan[0][0])], max_qualify=20
    )
    source = provider(bridge, "t")
    original = source.resolve

    async def limited(release, candidate):
        if "?tFilm" in candidate.url:
            raise FetchError("coupure")
        return await original(release, candidate)

    source.resolve = limited
    seen, offset = [], 0
    for _ in range(12):
        page, _total, response, _items = await request(bridge, offset)
        seen += page
        if (following := response.headers.get("x-ddl-next-offset")) is None:
            break
        offset = int(following)
    assert len(seen) == len(set(seen)) == 30


async def test_a_grab_is_not_held_by_a_plugin_slow_to_stop(bridge_factory, tmp_path, monkeypatch):
    bridge = await build_paged(bridge_factory, tmp_path, monkeypatch, 1)
    _seen, _total, _response, items = await request(bridge, 0)
    link = items[0].find("enclosure").get("url")
    bridge.services.registry.instances["catalogue"].timeout = 0.3
    bridge.services.resolver._links.clear()

    async def stubborn(release):
        try:
            await asyncio.sleep(30)
        finally:
            await asyncio.sleep(3)

    provider(bridge, "catalogue").get_links = stubborn
    started = time.monotonic()
    response = await bridge.client.get(link.split(bridge.services.settings.public_url)[-1])
    assert response.status_code != 200 and time.monotonic() - started < 1.5
    for task in list(bridge.services.resolver._lingering):
        task.cancel()
    await asyncio.gather(*bridge.services.resolver._lingering, return_exceptions=True)
