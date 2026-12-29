"""Lot 1 : coupe-circuit, classement des échecs et métriques."""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler

import pytest

from conftest import catalog_provider, start_server
from ddl_bridge.net.http import Exchange, RateLimited
from ddl_bridge.profiles import Profile
from ddl_bridge.sdk import Media, MediaType, SearchOutcome, SearchQuery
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
