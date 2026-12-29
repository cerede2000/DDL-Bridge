"""Lot 1 : coupe-circuit, classement des échecs et métriques."""

from __future__ import annotations

import asyncio
import time
from http.server import BaseHTTPRequestHandler

import pytest

from conftest import catalog_provider, start_server
from ddl_bridge.net.http import Exchange, RateLimited
from ddl_bridge.profiles import Profile
from ddl_bridge.sdk import Media, MediaType, ProviderError, SearchOutcome, SearchQuery
from ddl_bridge.search.health import CircuitBreaker, classify, failed_only
from ddl_bridge.search.metrics import latency_summary


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_two_transient_failures_open_then_a_single_probe_recovers():
    clock = Clock()
    breaker = CircuitBreaker(threshold=2, cooldown=300, clock=clock)
    assert breaker.acquire("s")
    breaker.failure("s", "timeout")
    assert breaker.state("s")["state"] == "closed" and breaker.acquire("s")
    breaker.failure("s", "network")
    assert breaker.state("s") == {
        "state": "open",
        "consecutive_failures": 2,
        "retry_in_seconds": 300,
        "last_failure_kind": "network",
        "trips": 1,
    }
    assert not breaker.acquire("s")
    clock.now += 301
    assert breaker.state("s")["state"] == "half_open"
    assert breaker.acquire("s")  # la sonde
    assert not breaker.acquire("s")  # pas de seconde sonde en même temps
    breaker.failure("s", "timeout")
    assert breaker.state("s")["retry_in_seconds"] == 600  # suspension doublée
    clock.now += 601
    assert breaker.acquire("s")
    breaker.success("s")
    assert breaker.state("s")["state"] == "closed"
    assert breaker.state("s")["consecutive_failures"] == 0


def test_abandoned_probe_is_tried_again():
    clock = Clock()
    breaker = CircuitBreaker(threshold=1, cooldown=10, clock=clock)
    breaker.failure("s", "server")
    clock.now += 11
    assert breaker.acquire("s")
    breaker.release("s")
    assert breaker.acquire("s")


@pytest.mark.parametrize("kind", ["auth", "forbidden", "verification_required"])
def test_access_refusals_suspend_at_once(kind):
    breaker = CircuitBreaker(threshold=5, cooldown=300)
    breaker.failure("s", kind)
    assert breaker.state("s")["state"] == "open"


def test_retry_after_is_followed_and_capped():
    breaker = CircuitBreaker(cooldown=300, max_cooldown=3600, clock=Clock())
    breaker.failure("s", "rate_limited", 42)
    assert breaker.state("s")["retry_in_seconds"] == 42
    breaker.failure("t", "rate_limited", 10**6)
    assert breaker.state("t")["retry_in_seconds"] == 3600
    breaker.failure("u", "rate_limited", None)
    assert breaker.state("u")["retry_in_seconds"] == 300


def test_zero_cooldown_disables_the_breaker():
    breaker = CircuitBreaker(threshold=1, cooldown=0)
    breaker.failure("s", "server")
    assert breaker.acquire("s")


def test_failures_are_told_apart():
    assert classify(TimeoutError(), []) == ("timeout", None)
    assert classify(RateLimited(12), []) == ("rate_limited", 12)
    assert classify(RuntimeError(), [Exchange(429, 30.0)]) == ("rate_limited", 30.0)
    assert classify(RuntimeError(), [Exchange(503)])[0] == "server"
    assert classify(RuntimeError(), [Exchange(401)])[0] == "auth"
    assert classify(RuntimeError(), [Exchange(403)])[0] == "forbidden"
    assert classify(OSError(), [])[0] == "network"
    assert classify(ValueError(), [Exchange(200)])[0] == "provider"
    assert failed_only([Exchange(500), Exchange(502)]) == "server"
    assert failed_only([Exchange(403), Exchange(200)]) == ""  # reconnexion réussie
    assert failed_only([Exchange(404)]) == ""
    assert failed_only([]) == ""


def test_percentiles_use_the_nearest_rank():
    summary = latency_summary(range(1, 101))
    assert (summary["p50"], summary["p95"], summary["p99"], summary["avg"]) == (50, 95, 99, 50)
    assert latency_summary([])["p50"] is None


def movie(title: str) -> SearchQuery:
    media = Media(type=MediaType.MOVIE, title=title, year=2020)
    return SearchQuery(media=media, media_type=MediaType.MOVIE)


def release(ident: str) -> dict:
    return {
        "id": ident,
        "name": "Film.2020.1080p.WEB",
        "links": [{"url": f"https://1fichier.com/?{ident}"}],
    }


async def build(bridge_factory, tmp_path, count=1, **settings):
    providers = [
        catalog_provider(tmp_path, [release(f"r{i}")], name=f"source{i}") for i in range(count)
    ]
    return await bridge_factory(providers, **settings)


def behave(services, name, behaviour) -> list:
    provider = services.registry.get(name).provider
    original, calls = provider.search, []

    async def search(query):
        calls.append(query)
        return await behaviour(provider, original, query)

    provider.search = search
    return calls


async def test_open_circuit_skips_the_source_but_not_the_others(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path, 2, circuit_cooldown_seconds=300)
    services = bridge.services

    async def down(provider, original, query):
        raise ConnectionError("injoignable")

    calls = behave(services, "source1", down)
    for number in range(4):
        result = await services.engine.search(Profile(), movie(f"Film {number}"))
    assert len(calls) == 2  # deux erreurs, puis la source est laissée tranquille
    assert result.partial
    assert [r.status for r in result.reports] == ["empty", "circuit_open"]
    assert services.engine.breaker.state("source1")["state"] == "open"
    metrics = services.engine.metrics.provider("source1").snapshot()
    assert metrics["searches"] == 2 and metrics["errors"] == 2
    assert metrics["skipped_circuit_open"] == 2
    assert metrics["error_kinds"] == {"network": 2}
    # Le refus n'est pas mis en cache : la reprise interroge aussitôt la source.
    assert services.engine.cache.statistics()["providers"]["source1"] == 2


async def test_empty_results_never_open_the_circuit(bridge_factory, tmp_path):
    services = (await build(bridge_factory, tmp_path)).services
    for number in range(5):
        result = await services.engine.search(Profile(), movie(f"Absent {number}"))
        assert result.reports[0].status == "empty" and not result.partial
    assert services.engine.breaker.state("source0")["state"] == "closed"


async def test_partial_with_results_is_not_a_failure(bridge_factory, tmp_path):
    services = (await build(bridge_factory, tmp_path)).services

    async def partial(provider, original, query):
        return SearchOutcome(status="partial", releases=await original(query))

    behave(services, "source0", partial)
    for _ in range(4):
        result = await services.engine.search(Profile(), movie("Film"), refresh=True)
    assert result.partial and len(result.groups) == 1
    assert services.engine.breaker.state("source0")["state"] == "closed"


async def test_a_slow_source_does_not_hold_back_the_others(bridge_factory, tmp_path):
    services = (await build(bridge_factory, tmp_path, 3, search_budget_seconds=0.05)).services

    async def slow(provider, original, query):
        await asyncio.sleep(5)
        return []

    behave(services, "source1", slow)
    result = await services.engine.search(Profile(), movie("Film"))
    assert [r.status for r in result.reports] == ["ok", "timeout", "ok"]
    assert result.reports[1].error_kind == "timeout"
    assert len(result.groups[0].members) == 2
    assert services.engine.metrics.provider("source1").snapshot()["timeouts"] == 1


def status_server(status: int, headers: dict | None = None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(status)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", "0")
            self.end_headers()

    return start_server(Handler)


@pytest.mark.parametrize(
    ("status", "headers", "kind"),
    [
        (500, {}, "server"),
        (401, {}, "auth"),
        (403, {}, "forbidden"),
        (429, {"Retry-After": "77"}, "rate_limited"),
    ],
)
async def test_an_http_error_is_never_an_empty_result(
    bridge_factory, tmp_path, status, headers, kind
):
    server, url = status_server(status, headers)
    try:
        services = (await build(bridge_factory, tmp_path)).services

        async def swallows(provider, original, query):
            await provider.http.get(url + "/recherche")
            return []  # la source avale l'erreur et rend une liste vide

        behave(services, "source0", swallows)
        result = await services.engine.search(Profile(), movie("Film"))
        report = result.reports[0]
        assert (report.status, report.error_kind) == ("error", kind)
        assert result.partial
        state = services.db.fetchone("SELECT state FROM provider_cache")["state"]
        assert state == "error"
        if kind == "rate_limited":
            assert report.retry_after == 77
            assert 70 < services.engine.breaker.state("source0")["retry_in_seconds"] <= 77
    finally:
        server.shutdown()
        server.server_close()


async def test_diagnostics_keep_old_fields_and_add_metrics(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    await bridge.items(t="movie", q="Film")
    await bridge.items(t="movie", q="Film")
    response = await bridge.client.get("/diagnostics.json", headers={"X-Api-Key": "admin-key"})
    body = response.json()
    (provider,) = body["providers"]
    assert {"last_search", "resolutions", "allow_http2", "last_http_response"} <= set(provider)
    assert provider["circuit_breaker"]["state"] == "closed"
    metrics = provider["metrics"]
    assert (metrics["searches"], metrics["cache_hits"], metrics["cache_misses"]) == (1, 1, 1)
    assert metrics["cache_hit_rate"] == 0.5 and metrics["raw_results"] == 2
    assert body["search"]["requests"] == 2
    assert body["cache"]["entries"] == 1
    assert body["last_qualification"]["newznab"]["provider_reports"][0]["cached"] is True


# Défauts relevés par la relecture du lot 1.


def test_late_verdicts_do_not_change_a_circuit_that_moved_on():
    clock = Clock()
    breaker = CircuitBreaker(threshold=1, cooldown=10, clock=clock)
    slow, quick = breaker.acquire("s"), breaker.acquire("s")
    breaker.failure("s", "server", ticket=quick)
    breaker.success("s", slow)  # appel parti avant l'ouverture
    assert breaker.state("s")["state"] == "open"
    breaker.failure("s", "rate_limited", 5000, ticket=slow)
    assert breaker.state("s")["retry_in_seconds"] == 10


def test_only_the_probe_releases_the_probe():
    clock = Clock()
    breaker = CircuitBreaker(threshold=1, cooldown=10, clock=clock)
    before = breaker.acquire("s")
    breaker.failure("s", "server")
    clock.now += 11
    probe = breaker.acquire("s")
    assert probe.probe
    breaker.release("s", before)
    assert not breaker.acquire("s")
    breaker.release("s", probe)
    assert breaker.acquire("s")


def test_retry_after_does_not_inflate_the_backoff():
    clock = Clock()
    breaker = CircuitBreaker(threshold=1, cooldown=10, clock=clock)
    breaker.failure("s", "server", retry_after=900)
    clock.now += 901
    breaker.failure("s", "server", ticket=breaker.acquire("s"))
    assert breaker.state("s")["retry_in_seconds"] == 20


def test_a_network_failure_is_not_read_as_an_old_refusal():
    assert classify(OSError(), [Exchange(401)])[0] == "network"


async def test_a_dead_feed_does_not_suspend_the_search(bridge_factory, tmp_path):
    services = (await build(bridge_factory, tmp_path)).services
    provider = services.registry.get("source0").provider

    async def broken(limit):
        raise ConnectionError("flux mort")

    provider.recent = broken
    for _ in range(3):
        services.db.execute("DELETE FROM kv WHERE key = 'rss'")
        await services.engine.refresh_recent()
    assert services.engine.breaker.state("source0:recent")["state"] == "open"
    assert services.engine.breaker.state("source0")["state"] == "closed"
    assert services.engine.metrics.provider("source0").snapshot()["searches"] == 0
    # Une passe incomplète est retentée bientôt, pas au prochain intervalle.
    until = services.db.fetchone("SELECT expires_at FROM kv WHERE key = 'rss'")["expires_at"]
    assert until - time.time() <= 60
    services.engine.breaker.reset("source0")
    assert services.engine.breaker.state("source0:recent")["state"] == "closed"


async def test_our_own_budget_is_not_held_against_a_source_that_answers(bridge_factory, tmp_path):
    server, url = status_server(200)
    try:
        services = (await build(bridge_factory, tmp_path, search_budget_seconds=0.5)).services

        async def busy(provider, original, query):
            await provider.http.get(url + "/recherche")
            await asyncio.sleep(5)
            return []

        behave(services, "source0", busy)
        for number in range(4):
            result = await services.engine.search(Profile(), movie(f"Film {number}"))
            assert result.reports[0].status == "timeout"
        assert services.engine.breaker.state("source0")["state"] == "closed"
    finally:
        server.shutdown()
        server.server_close()


async def test_a_partial_answer_without_result_is_neutral(bridge_factory, tmp_path):
    services = (await build(bridge_factory, tmp_path)).services

    async def partial(provider, original, query):
        return SearchOutcome(status="partial", releases=[])

    behave(services, "source0", partial)
    for _ in range(4):
        await services.engine.search(Profile(), movie("Film"), refresh=True)
    assert services.engine.breaker.state("source0")["state"] == "closed"


async def test_one_broken_release_does_not_break_the_search(bridge_factory, tmp_path):
    services = (await build(bridge_factory, tmp_path, 2)).services

    async def absurd(provider, original, query):
        releases = await original(query)
        huge = releases[0].model_copy(update={"size": 10**30, "ref": "enorme"})
        return [huge, *releases]

    behave(services, "source0", absurd)
    result = await services.engine.search(Profile(), movie("Film"))
    assert [r.status for r in result.reports] == ["ok", "ok"]
    assert result.reports[0].rejected == {"illisible": 1}
    assert len(result.groups[0].members) == 2


async def test_refreshes_of_the_same_question_share_one_call(bridge_factory, tmp_path):
    services = (await build(bridge_factory, tmp_path, cache_ttl_seconds=0)).services

    async def slow(provider, original, query):
        await asyncio.sleep(0.05)
        return await original(query)

    calls = behave(services, "source0", slow)
    first, second = await asyncio.gather(
        services.engine.search(Profile(), movie("Film"), refresh=True),
        services.engine.search(Profile(), movie("Film"), refresh=True),
    )
    assert len(calls) == 1
    assert len(first.groups) == len(second.groups) == 1
    await services.engine.search(Profile(), movie("Film"), refresh=True)
    assert len(calls) == 2  # une question posée après coup repart vers la source


async def test_new_secrets_open_a_new_cache_entry_and_close_the_circuit(bridge_factory, tmp_path):
    services = (await build(bridge_factory, tmp_path)).services
    instance = services.registry.get("source0")
    secret = ["ancien"]
    instance.secrets = lambda: secret[0]

    async def refused(provider, original, query):
        if secret[0] == "ancien":
            raise ProviderError("refusé")
        return await original(query)

    calls = behave(services, "source0", refused)
    for _ in range(3):
        result = await services.engine.search(Profile(), movie("Film"))
    assert len(calls) == 1  # erreur en cache, puis rien de plus
    secret[0] = "nouveau"
    result = await services.engine.search(Profile(), movie("Film"))
    assert result.reports[0].status == "ok" and len(calls) == 2
    assert services.engine.breaker.state("source0")["state"] == "closed"
