"""0.2.3 : le délai de vérification ne dépend plus du nombre de sources.

Sources synthétiques. Les bloquées sont classées devant (2160p), les saines
derrière (1080p puis 720p) : c'est le cas le plus défavorable.
"""

from __future__ import annotations

import asyncio
import time
from xml.etree import ElementTree as ET

import pytest

from conftest import NS, catalog_provider
from ddl_bridge.config_reload import snapshot
from ddl_bridge.resolve import pipeline, schedule
from ddl_bridge.sdk import Resolution, ResolutionState

BUDGET = 1.5
STAGES = ("details", "get_links", "resolve")
TOKEN = "stremio-token-0123456789"


def releases(source: str, resolution: str, count: int = 1, title: str = "Film") -> list[dict]:
    return [
        {
            "id": f"{source}-{title}-{n}",
            "name": f"{title}.2020.FRENCH.{resolution}.WEB-DL.x264-{source.upper()}{n}",
            "links": [{"url": f"https://1fichier.com/?{source}{title}{n}"}],
        }
        for n in range(count)
    ]


def direct(source: str, resolution: str, url: str) -> list[dict]:
    name = f"Film.2020.FRENCH.{resolution}.WEB-DL.x264-{source.upper()}0"
    return [{"id": source, "name": name, "links": [{"url": url}], "imdb_id": "tt1727587"}]


async def build(bridge_factory, tmp_path, monkeypatch, plan, *, budget=BUDGET, **settings):
    """``plan`` : (source, résolution, nombre de versions)."""
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, releases(s, r, n), name=s) for s, r, n in plan],
        **settings,
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", budget)
    return bridge


def provider(bridge, name):
    return bridge.services.registry.instances[name].provider


def hang(bridge, name: str, stage: str = "get_links", calls: list | None = None):
    original = getattr(provider(bridge, name), stage)

    async def blocked(*args):
        if calls is not None:
            calls.append(name)
        await asyncio.sleep(30)

    setattr(provider(bridge, name), stage, blocked)
    return lambda: setattr(provider(bridge, name), stage, original)


def delay(bridge, name: str, seconds: float, stage: str = "get_links"):
    original = getattr(provider(bridge, name), stage)

    async def slow(*args):
        await asyncio.sleep(seconds)
        return await original(*args)

    setattr(provider(bridge, name), stage, slow)


async def search(bridge, **params):
    started = time.monotonic()
    response = await bridge.client.get(
        "/api", params={"apikey": "nzb-key", "t": "movie", "q": "Film", **params}
    )
    root = ET.fromstring(response.content)
    names = [i.findtext("title").rsplit("-", 1)[1] for i in root.findall("channel/item")]
    return names, dict(response.headers), time.monotonic() - started


def guids(response) -> list[str]:
    return [i.findtext("guid") for i in ET.fromstring(response.content).findall("channel/item")]


def pending() -> list[str]:
    """Les tâches de vérification encore en cours : il ne doit pas en rester."""
    return [
        repr(task.get_coro())
        for task in asyncio.all_tasks()
        if task is not asyncio.current_task()
        and any(word in repr(task.get_coro()) for word in ("_qualify_lane", "Resolver._ask"))
    ]


# -- matrice : total, bloquées, saines ----------------------------------------

MATRIX = [
    (1, 0, 1),
    (1, 1, 0),
    (2, 1, 1),
    (3, 2, 1),
    (4, 3, 1),
    (5, 4, 1),
    (8, 7, 1),
    (10, 5, 5),
]


async def test_search_qualification_budget_is_capped(bridge_factory, tmp_path, monkeypatch):
    """La recherche /api (Prowlarr) reste rapide quelle que soit la config : son
    budget de qualification est plafonné, même si ``qualify_budget_seconds`` est
    relevé (par variable d'environnement en production, p. ex. 60 s). La remise,
    §3 et le Stream gardent la valeur configurée."""
    from ddl_bridge.api.newznab import SEARCH_QUALIFY_BUDGET_CAP

    bridge = await build(bridge_factory, tmp_path, monkeypatch, [("saine", "1080p", 1)], budget=60)
    await search(bridge)
    report = bridge.services.last_qualification["newznab"]
    assert report["qualification"]["budget_seconds"] == SEARCH_QUALIFY_BUDGET_CAP < 60


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("total, blocked, healthy", MATRIX)
async def test_healthy_sources_answer_whatever_the_number_of_blocked_ones(
    bridge_factory, tmp_path, monkeypatch, total, blocked, healthy, stage
):
    plan = [(f"bloquee{n}", "2160p", 2) for n in range(blocked)]
    plan += [(f"saine{n}", "1080p", 2) for n in range(healthy)]
    assert len(plan) == total
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan)
    for n in range(blocked):
        hang(bridge, f"bloquee{n}", stage)
    names, headers, elapsed = await search(bridge)
    assert sorted(names) == sorted(f"SAINE{n}{v}" for n in range(healthy) for v in range(2))
    # La durée ne dépend pas du nombre de sources bloquées.
    assert elapsed < BUDGET + 0.5
    assert headers["x-ddl-total-exact"] == ("false" if blocked else "true")
    report = bridge.services.last_qualification["newznab"]
    assert report["sources_stalled"] == sorted(f"bloquee{n}" for n in range(blocked))
    for n in range(healthy):
        load = report["qualification"]["providers"][f"saine{n}"]
        assert load["usable"] == 2 and load["open"] == 0 and load["circuit"] == "ferme"
        assert load["seconds"] < BUDGET / 2
    for n in range(blocked):
        load = report["qualification"]["providers"][f"bloquee{n}"]
        assert load["usable"] == 0 and load["open"] == 2
        assert load["open_reasons"] == {"delai": 2}
    assert not pending()


@pytest.mark.parametrize("total", [4, 10])
async def test_blocked_sources_are_paused_then_cost_nothing(
    bridge_factory, tmp_path, monkeypatch, total
):
    plan = [(f"bloquee{n}", "2160p", 1) for n in range(total - 1)] + [("saine", "1080p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=0.8)
    calls: list[str] = []
    restores = [hang(bridge, f"bloquee{n}", calls=calls) for n in range(total - 1)]
    for _ in range(3):
        assert (await search(bridge))[0] == ["SAINE0"]
    resolver = bridge.services.resolver
    assert all(resolver.circuit(f"bloquee{n}") == "pause_delai" for n in range(total - 1))
    assert resolver.circuit("saine") == "ferme"
    before = len(calls)
    names, _, elapsed = await search(bridge)
    assert names == ["SAINE0"] and elapsed < 0.4 and len(calls) == before
    # Rétablies et réarmées, elles reviennent dès la recherche suivante.
    for restore in restores:
        restore()
    for n in range(total - 1):
        resolver.forget_failures(f"bloquee{n}")
    assert len((await search(bridge))[0]) == total


async def test_the_audit_scenario_three_blocked_before_one_healthy(
    bridge_factory, tmp_path, monkeypatch
):
    """Reproduction de l'audit 0.2.2 : 3 s de délai, 0 résultat en 3,016 s."""
    plan = [(s, "2160p", 1) for s in ("a", "b", "c")] + [("d", "1080p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=3.0)
    for name in ("a", "b", "c"):
        hang(bridge, name)
    delay(bridge, "d", 0.5)
    names, headers, elapsed = await search(bridge)
    assert names == ["D0"] and elapsed < 3.0
    assert headers["x-ddl-qualification-status"] == "complete"


async def test_healthy_source_ranked_last_and_slow_keeps_the_whole_delay(
    bridge_factory, tmp_path, monkeypatch
):
    plan = [(f"bloquee{n}", "2160p", 3) for n in range(6)] + [("lente", "720p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan)
    for n in range(6):
        hang(bridge, f"bloquee{n}")
    delay(bridge, "lente", 0.75 * BUDGET)
    names, _, _ = await search(bridge)
    assert names == ["LENTE0"]
    assert bridge.services.resolver.circuit("lente") == "ferme"


async def test_more_sources_than_slots_still_reach_the_last_one(
    bridge_factory, tmp_path, monkeypatch
):
    monkeypatch.setattr(schedule, "SLOTS", 4)
    plan = [(f"bloquee{n}", "2160p", 1) for n in range(11)] + [("saine", "1080p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=2.0)
    for n in range(11):
        hang(bridge, f"bloquee{n}")
    names, _, elapsed = await search(bridge)
    assert names == ["SAINE0"] and elapsed < 2.5
    # Coupées à leur tour (un tiers du délai), elles ne sont pas mises en cause
    # pour autant : elles n'ont pas eu la moitié du délai.
    assert not any(bridge.services.resolver.paused(f"bloquee{n}") for n in range(11))
    assert not pending()


@pytest.mark.parametrize("sources", [2, 5, 10])
async def test_several_healthy_sources_of_varied_latency(
    bridge_factory, tmp_path, monkeypatch, sources
):
    plan = [(f"t{n}", "1080p", 3) for n in range(sources)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=3.0)
    for n in range(sources):
        delay(bridge, f"t{n}", 0.02 * (sources - n))  # la première est la plus lente
    first, headers, _ = await search(bridge, limit=100)
    assert len(first) == 3 * sources and headers["x-ddl-total-exact"] == "true"
    # L'ordre suit le classement, pas l'ordre d'arrivée des réponses.
    bridge.services.resolver._links.clear()
    bridge.services.db.execute("DELETE FROM resolutions")
    for n in range(sources):
        delay(bridge, f"t{n}", 0.02 * n)
    assert (await search(bridge, limit=100))[0] == first


async def test_a_slow_source_with_many_versions_does_not_starve_the_others(
    bridge_factory, tmp_path, monkeypatch
):
    plan = [("lente", "2160p", 40), ("saine", "1080p", 4)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan)
    delay(bridge, "lente", 0.4)
    names, headers, elapsed = await search(bridge)
    assert sum(n.startswith("SAINE") for n in names) == 4
    assert 4 <= sum(n.startswith("LENTE") for n in names) <= 10  # deux à la fois
    assert elapsed < BUDGET + 0.5 and headers["x-ddl-qualification-status"] == "timeout"
    assert not bridge.services.resolver.paused("lente")  # elle répond


async def test_a_source_that_always_fails_fast_hides_nothing(bridge_factory, tmp_path, monkeypatch):
    plan = [("panne", "2160p", 30), ("saine", "1080p", 3)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan)
    calls = []

    async def down(release):
        calls.append(release)
        raise OSError("503")

    provider(bridge, "panne").get_links = down
    names, headers, elapsed = await search(bridge)
    assert sorted(names) == ["SAINE0", "SAINE1", "SAINE2"] and elapsed < 1
    assert headers["x-ddl-total-exact"] == "false"  # un échec ne conclut rien
    assert bridge.services.resolver.circuit("panne") == "pause_echecs"
    assert len(calls) <= pipeline.FAILURES_BEFORE_PAUSE + schedule.WORKERS
    assert bridge.services.resolver.circuit("saine") == "ferme"


async def test_a_source_with_many_dead_versions_does_not_use_up_the_limit(
    bridge_factory, tmp_path, monkeypatch
):
    plan = [("morte", "2160p", 30), ("saine", "1080p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, max_qualify=1)

    async def gone(release, candidate):
        return Resolution(state=ResolutionState.UNAVAILABLE)

    provider(bridge, "morte").resolve = gone
    names, _, _ = await search(bridge, limit=2)
    assert names == ["SAINE0"]
    report = bridge.services.last_qualification["newznab"]
    assert report["status"] == "budget_exhausted" and report["qualification"]["limit_reached"]


async def test_a_blocked_version_does_not_hold_its_place_in_the_profile(
    bridge_factory, tmp_path, monkeypatch
):
    """``max_per_resolution`` : une version en attente ne réserve pas la place."""
    plan = [("lente", "1080p", 1), ("saine", "1080p", 2)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan)
    config = bridge.services.settings.config_dir
    config.mkdir(parents=True, exist_ok=True)
    (config / "profiles.yaml").write_text(
        "profiles:\n  default: {max_per_resolution: 1}\n", encoding="utf-8"
    )
    assert await bridge.services.reload_configuration(snapshot(config))
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", BUDGET)
    hang(bridge, "lente")
    names, _, _ = await search(bridge)
    assert len(names) == 1 and names[0].startswith("SAINE")


# -- miroirs, concurrence, annulation -----------------------------------------


def mirrors(source: str) -> list[dict]:
    return [
        {
            "id": source,
            "name": "Film.2020.FRENCH.1080p.WEB-DL.x264-SAME",
            "links": [{"url": f"https://1fichier.com/?{source}"}],
        }
    ]


async def test_a_blocked_mirror_costs_nothing_once_another_answered(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, mirrors(n), name=n) for n in ("lente", "saine")]
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", 10)
    hang(bridge, "lente")
    delay(bridge, "saine", 0.05)  # la bloquée a le temps de commencer
    names, _, elapsed = await search(bridge)
    assert names == ["SAME"] and elapsed < 1
    # Interrompue parce qu'elle ne servait plus : ce n'est pas une panne.
    load = bridge.services.last_qualification["newznab"]["qualification"]["providers"]["lente"]
    assert load["cancelled"] == 1 and load["cut"] == 0
    for _ in range(3):  # le verdict du miroir est connu : l'autre n'est plus appelée
        names, _, elapsed = await search(bridge)
        assert names == ["SAME"] and elapsed < 1
    assert bridge.services.resolver.circuit("lente") == "ferme"
    assert not pending()


async def test_simultaneous_searches_make_one_call_per_version_and_one_strike(
    bridge_factory, tmp_path, monkeypatch
):
    plan = [("bloquee", "2160p", 2), ("saine", "1080p", 5)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan)
    blocked: list[str] = []
    hang(bridge, "bloquee", calls=blocked)
    delay(bridge, "saine", 0.05)
    asked = []
    original = provider(bridge, "saine").get_links

    async def get_links(release):
        asked.append(release.name)
        return await original(release)

    provider(bridge, "saine").get_links = get_links
    answers = await asyncio.gather(*(search(bridge) for _ in range(8)))
    assert all(len(names) == 5 for names, _, _ in answers)
    assert sorted(asked) == sorted(set(asked)) and len(asked) == 5
    assert len(blocked) == 2
    # Huit demandes qui constatent le même incident ne le comptent qu'une fois.
    assert bridge.services.resolver._stalls["bloquee"][0] == 1
    assert not pending()


async def test_simultaneous_different_searches(bridge_factory, tmp_path, monkeypatch):
    bridge = await bridge_factory(
        [
            catalog_provider(
                tmp_path,
                releases("saine", "1080p", 4) + releases("saine", "1080p", 3, "Autre"),
                name="saine",
            ),
            catalog_provider(tmp_path, releases("lente", "2160p", 2), name="lente"),
        ]
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", BUDGET)
    hang(bridge, "lente")
    answers = await asyncio.gather(*(search(bridge, q=q) for q in ("Film", "Autre") * 3))
    assert [len(names) for names, _, _ in answers] == [4, 3] * 3


async def test_a_client_that_gives_up_leaves_nothing_behind(bridge_factory, tmp_path, monkeypatch):
    plan = [("a", "2160p", 4), ("b", "1080p", 4)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=20)
    hang(bridge, "a")
    hang(bridge, "b")
    task = asyncio.create_task(search(bridge))
    await asyncio.sleep(0.3)
    assert pending()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    assert not pending()
    assert not bridge.services.resolver._flights
    assert not bridge.services.resolver.paused("a")


async def test_a_call_shared_by_two_searches_survives_the_first_one_leaving(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await build(bridge_factory, tmp_path, monkeypatch, [("t", "1080p", 1)], budget=20)
    delay(bridge, "t", 0.4)
    first = asyncio.create_task(search(bridge))
    await asyncio.sleep(0.1)
    second = asyncio.create_task(search(bridge))
    await asyncio.sleep(0.1)
    first.cancel()
    names, _, _ = await second
    assert names == ["T0"]


async def test_a_plugin_raising_its_own_timeout_is_a_failure_not_our_delay(
    bridge_factory, tmp_path, monkeypatch
):
    plan = [("a", "2160p", 1), ("b", "1080p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan)

    async def timeout(*args):
        raise TimeoutError

    for stage in ("get_links", "resolve"):
        original = getattr(provider(bridge, "a"), stage)
        setattr(provider(bridge, "a"), stage, timeout)
        names, _, _ = await search(bridge)
        assert names == ["B0"]
        setattr(provider(bridge, "a"), stage, original)
        bridge.services.resolver.forget_failures("a")
        bridge.services.db.execute("DELETE FROM resolutions")
        bridge.services.resolver._links.clear()


async def test_waiting_for_the_domain_quota_is_not_held_against_a_source(
    bridge_factory, tmp_path, monkeypatch
):
    from ddl_bridge.net.http import queued_time

    bridge = await build(bridge_factory, tmp_path, monkeypatch, [("t", "1080p", 1)])

    async def queued(release):
        queued_time.get().add(BUDGET)  # tout le temps passé à attendre son tour
        await asyncio.sleep(30)

    provider(bridge, "t").get_links = queued
    await search(bridge)
    assert not bridge.services.resolver._stalls


# -- reprise, cache, rechargement ---------------------------------------------


async def test_a_source_recovering_during_the_search_is_used(bridge_factory, tmp_path, monkeypatch):
    plan = [("lente", "2160p", 3), ("saine", "1080p", 1)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan)
    original = provider(bridge, "lente").get_links
    answered = asyncio.Event()

    async def recovering(release):
        await answered.wait()
        return await original(release)

    provider(bridge, "lente").get_links = recovering
    asyncio.get_running_loop().call_later(0.4, answered.set)
    names, headers, elapsed = await search(bridge)
    assert len(names) == 4 and headers["x-ddl-total-exact"] == "true" and elapsed < BUDGET


async def test_known_verdicts_need_no_call_and_no_delay(bridge_factory, tmp_path, monkeypatch):
    plan = [("a", "2160p", 3), ("b", "1080p", 3)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan)
    first = (await search(bridge))[0]
    calls: list[str] = []
    for name in ("a", "b"):
        hang(bridge, name, "details", calls)
    names, _, elapsed = await search(bridge)
    assert names == first and not calls and elapsed < 0.5
    load = bridge.services.last_qualification["newznab"]["qualification"]["providers"]["a"]
    assert load["cached"] == 3 and load["verified"] == 0


async def test_expired_verdicts_are_checked_again(bridge_factory, tmp_path, monkeypatch):
    bridge = await build(bridge_factory, tmp_path, monkeypatch, [("t", "1080p", 2)])
    await search(bridge)
    bridge.services.db.execute("UPDATE resolutions SET expires_at = ?", (time.time() - 1,))
    calls = []
    original = provider(bridge, "t").resolve

    async def resolve(release, candidate):
        calls.append(release.name)
        return await original(release, candidate)

    provider(bridge, "t").resolve = resolve
    assert len((await search(bridge))[0]) == 2 and len(calls) == 2


# -- sorties Stremio et console -----------------------------------------------


@pytest.mark.parametrize("total, blocked, healthy", [(1, 0, 1), (4, 3, 1), (8, 7, 1), (10, 5, 5)])
async def test_stremio_with_many_blocked_sources(
    bridge_factory, tmp_path, monkeypatch, media, total, blocked, healthy
):
    plan = [(f"bloquee{n}", "2160p", f"{media}/media/b{n}.mp4") for n in range(blocked)]
    plan += [(f"saine{n}", "1080p", f"{media}/media/s{n}.mp4") for n in range(healthy)]
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, direct(s, r, u), name=s) for s, r, u in plan]
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", BUDGET)
    for n in range(blocked):
        hang(bridge, f"bloquee{n}")
    started = time.monotonic()
    response = await bridge.client.get(f"/{TOKEN}/stream/movie/tt1727587.json")
    assert time.monotonic() - started < BUDGET + 0.5
    streams = response.json()["streams"]
    assert len(streams) == healthy
    # « private » depuis 0.8.1 : une réponse vaut pour ce seul jeton.
    kept = "private, no-store" if blocked else "private, max-age=60"
    assert response.headers["Cache-Control"] == kept
    report = bridge.services.last_qualification["stremio"]
    assert report["sources_stalled"] == sorted(f"bloquee{n}" for n in range(blocked))
    assert not pending()


@pytest.mark.parametrize("total, blocked, healthy", [(2, 1, 1), (8, 7, 1)])
async def test_console_diagnostic_is_isolated_and_leaves_no_trace(
    bridge_factory, tmp_path, monkeypatch, total, blocked, healthy
):
    plan = [(f"bloquee{n}", "2160p", 1) for n in range(blocked)]
    plan += [(f"saine{n}", "1080p", 1) for n in range(healthy)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan)
    for n in range(blocked):
        hang(bridge, f"bloquee{n}")
    database = bridge.services.db
    tables = ("releases", "resolutions", "observed", "kv")

    def snapshot():
        return {t: database.fetchall(f"SELECT * FROM {t}") for t in tables}

    before = [[tuple(row) for row in rows] for rows in snapshot().values()]
    for _ in range(4):
        response = await bridge.client.post(
            "/admin/api/search",
            json={"kind": "movie", "query": "Film", "qualify": 10},
            headers={"X-Api-Key": "admin-key"},
        )
        assert response.status_code == 200, response.text
    body = response.json()
    states = [g["qualification"]["status"] for g in body["groups"]]
    assert states.count("utilisable") == healthy and states.count("delai_depasse") == blocked
    assert body["qualification"]["providers"]["saine0"]["usable"] == 1
    assert "1fichier" not in response.text
    assert [[tuple(row) for row in rows] for rows in snapshot().values()] == before
    assert not bridge.services.resolver._stalls and not bridge.services.resolver._links
    assert not pending()


async def test_scaling_with_the_number_of_sources(bridge_factory, tmp_path, monkeypatch):
    """Vingt sources saines : toutes répondent, sans dépasser les places."""
    plan = [(f"t{n:02d}", "1080p", 2) for n in range(20)]
    bridge = await build(bridge_factory, tmp_path, monkeypatch, plan, budget=5.0)
    running, peak = 0, 0
    for name, _, _ in plan:
        original = provider(bridge, name).get_links

        async def counted(release, original=original):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            try:
                await asyncio.sleep(0.02)
                return await original(release)
            finally:
                running -= 1

        provider(bridge, name).get_links = counted
    names, headers, _ = await search(bridge, limit=100)
    assert len(names) == 40 and headers["x-ddl-total-exact"] == "true"
    assert peak <= schedule.SLOTS
    root = ET.fromstring(
        (
            await bridge.client.get("/api", params={"apikey": "nzb-key", "t": "movie", "q": "Film"})
        ).content
    )
    assert root.find(f"channel/{NS}response").get("total") == "40"
