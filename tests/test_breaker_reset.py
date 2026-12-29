"""Audit post-0.2.0 : un billet d'avant une réinitialisation ne compte plus."""

from __future__ import annotations

import asyncio

import pytest

from conftest import catalog_provider
from ddl_bridge.net.http import FetchError, RateLimited
from ddl_bridge.search.health import CircuitBreaker, feed


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def breaker(**options) -> tuple[CircuitBreaker, Clock]:
    clock = Clock()
    return CircuitBreaker(clock=clock, **options), clock


def test_an_old_refusal_cannot_reopen_a_reset_circuit():
    circuits, _ = breaker()
    old = circuits.acquire("s")
    circuits.reset("s")
    circuits.failure("s", "forbidden", ticket=old)
    assert circuits.state("s")["state"] == "closed" and circuits.acquire("s") is not None


def test_successive_resets_never_revive_a_ticket():
    circuits, _ = breaker()
    tickets = []
    for _ in range(5):
        tickets.append(circuits.acquire("s"))
        circuits.reset("s")
    circuits.acquire("s")
    for old in tickets:
        circuits.failure("s", "auth", ticket=old)
        circuits.release("s", old)
        assert circuits.outdated("s", old)
    assert circuits.state("s")["consecutive_failures"] == 0


def test_an_old_success_or_probe_does_not_close_the_new_circuit():
    circuits, clock = breaker()
    old = circuits.acquire("s")
    circuits.failure("s", "auth", ticket=old)
    clock.now += 301
    probe = circuits.acquire("s")
    assert probe.probe
    circuits.reset("s")
    circuits.failure("s", "auth", ticket=circuits.acquire("s"))
    circuits.success("s", probe)
    circuits.release("s", probe)
    circuits.success("s", old)
    assert circuits.state("s")["state"] == "open"
    clock.now += 301
    new_probe = circuits.acquire("s")
    circuits.release("s", probe)  # ancienne libération : la sonde reste prise
    assert new_probe.probe and circuits.acquire("s") is None


@pytest.mark.parametrize("kind", ["auth", "forbidden", "rate_limited", "server", "timeout"])
def test_every_failure_suspends_for_its_period(kind):
    circuits, clock = breaker(threshold=1)
    circuits.failure("s", kind, ticket=circuits.acquire("s"))
    assert circuits.acquire("s") is None
    clock.now += 299
    assert circuits.acquire("s") is None
    clock.now += 2
    assert circuits.acquire("s").probe


def test_automatic_reset_keeps_the_wait_asked_by_the_source():
    circuits, clock = breaker()
    circuits.failure("s", "rate_limited", 120, ticket=circuits.acquire("s"))
    circuits.failure(feed("s"), "auth", ticket=circuits.acquire(feed("s")))
    old = circuits.acquire("autre")
    circuits.reset("s", keep_rate_limit=True)
    circuits.failure("s", "auth", ticket=old)  # billet d'un autre circuit, périmé
    assert circuits.state("s")["retry_in_seconds"] == 120
    assert circuits.state(feed("s"))["state"] == "closed"  # un refus, lui, est oublié
    clock.now += 121
    assert circuits.acquire("s").probe
    circuits.reset("s")  # manuelle : tout repart
    assert circuits.acquire("s").probe is False


def test_the_feed_has_its_own_circuit():
    circuits, _ = breaker()
    circuits.failure(feed("s"), "auth", ticket=circuits.acquire(feed("s")))
    assert circuits.acquire("s") is not None and circuits.acquire(feed("s")) is None


def film() -> dict:
    name = "Film.2020.FRENCH.1080p.WEB-DL.x264-A"
    return {"id": "a", "name": name, "links": [{"url": "https://1fichier.com/?a"}]}


async def running_search(bridge_factory, tmp_path, failure: Exception):
    bridge = await bridge_factory([catalog_provider(tmp_path, [film()], name="source")])
    provider = bridge.services.registry.instances["source"].provider
    original = provider.search
    gate, started = asyncio.Event(), asyncio.Event()

    async def search(query):
        started.set()
        await gate.wait()
        raise failure

    provider.search = search
    task = asyncio.create_task(bridge.items(t="movie", q="Film"))
    await started.wait()
    provider.search = original
    return bridge, gate, task


@pytest.mark.parametrize("failure", [FetchError("réseau"), RateLimited(600)])
async def test_a_manual_reset_during_a_search_ignores_its_failure(
    bridge_factory, tmp_path, failure
):
    bridge, gate, task = await running_search(bridge_factory, tmp_path, failure)
    response = await bridge.client.post(
        "/admin/api/providers/source/reset",
        json={"confirm": True},
        headers={"X-Api-Key": "admin-key"},
    )
    assert response.status_code == 200
    gate.set()
    assert await task == []
    assert bridge.services.engine.breaker.state("source")["state"] == "closed"
    # L'échec d'avant la réinitialisation n'est pas resté en cache non plus.
    assert len(await bridge.items(t="movie", q="Film")) == 1


async def test_a_manual_reset_forgets_cached_errors(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, [film()], name="source")])
    provider = bridge.services.registry.instances["source"].provider
    original = provider.search

    async def broken(query):
        raise FetchError("réseau")

    provider.search = broken
    assert await bridge.items(t="movie", q="Film") == []
    provider.search = original
    assert await bridge.items(t="movie", q="Film") == []  # erreur encore en cache
    await bridge.client.post(
        "/admin/api/providers/source/reset",
        json={"confirm": True},
        headers={"X-Api-Key": "admin-key"},
    )
    assert len(await bridge.items(t="movie", q="Film")) == 1


async def test_an_empty_answer_is_not_a_failure(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, [film()], name="source")])
    for year in range(5):
        assert await bridge.items(t="movie", q=f"Absent {2000 + year}") == []
    assert bridge.services.engine.breaker.state("source")["state"] == "closed"


async def test_new_credentials_during_a_search_ignore_its_refusal(bridge_factory, tmp_path):
    bridge, gate, task = await running_search(bridge_factory, tmp_path, FetchError("refus"))
    bridge.services.registry.instances["source"].secrets = lambda: "nouveaux"
    assert len(await bridge.items(t="movie", q="Film 2020")) == 1
    gate.set()
    await task
    assert bridge.services.engine.breaker.state("source")["consecutive_failures"] == 0
    assert bridge.services.engine.cache.statistics()["states"]["error"] == 0


async def test_new_credentials_also_reopen_the_feed(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, [film()], name="source")])
    engine = bridge.services.engine
    circuit = feed("source")
    instance = bridge.services.registry.instances["source"]
    engine._check_credentials(instance)
    engine.breaker.failure(circuit, "auth", ticket=engine.breaker.acquire(circuit))
    instance.secrets = lambda: "nouveaux"
    await engine.refresh_recent()
    assert engine.breaker.state(circuit)["state"] == "closed"
