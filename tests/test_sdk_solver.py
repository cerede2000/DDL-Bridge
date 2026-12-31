"""``context.solver`` (SDK 2.0) à travers le vrai registre : droits de
l'instance, addons, liens, jetons, coupe-circuit et réglages obsolètes."""

from __future__ import annotations

import asyncio
import logging
import time

import pytest

from conftest import start_server
from ddl_bridge.config import load_settings
from ddl_bridge.resolve.renderer import rendering
from ddl_bridge.sdk import ResolvedLink, SolverError, SolverService
from test_solver_client import Api, says

PLUGIN = """
from pydantic import BaseModel, ConfigDict

from ddl_bridge.sdk import Provider


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")


class P(Provider):
    config_model = Config

    async def search(self, query):
        return []

    async def get_links(self, release):
        return []
"""

MANIFEST = """
sdk_version: "2.0"
id: solver_plugin
name: Essai du solver
version: 1.0.0
entrypoint: "provider:P"
capabilities: [search, links]
domains: []
"""


@pytest.fixture
def api():
    Api.requests, Api.answers, Api.delay = [], {}, 0.0
    server, url = start_server(Api)
    yield url
    server.shutdown()
    server.server_close()


@pytest.fixture
def built(bridge_factory, tmp_path, monkeypatch):
    from conftest import make_settings

    async def dns(host, port):
        return ["127.0.0.1"] if host == "127.0.0.1" else ["93.184.216.34"]

    monkeypatch.setattr("ddl_bridge.net.safety.resolve_host", dns)
    directory = make_settings(tmp_path).config_dir / "providers/solver_plugin"
    directory.mkdir(parents=True)
    (directory / "provider.py").write_text(PLUGIN, encoding="utf-8")
    (directory / "manifest.yaml").write_text(MANIFEST, encoding="utf-8")

    async def build(url: str, *, allow_render: bool = True, **settings):
        entry = {
            "id": "p",
            "type": "solver_plugin",
            "enabled": True,
            "trusted": True,
            "allow_render": allow_render,
            "domains": ["site.example"],
        }
        settings.setdefault("solver_enabled", True)
        bridge = await bridge_factory([entry], solver_url=url, demo=False, **settings)
        assert not bridge.services.registry.errors
        instance = bridge.services.registry.get("p")
        return bridge.services, instance, instance.provider.context

    return build


async def reason(work) -> str:
    with pytest.raises(SolverError) as raised:
        await work
    return raised.value.reason


async def test_without_a_solver_there_is_no_service(built, api):
    _, _, context = await built(api, solver_enabled=False)
    assert context.solver is None
    assert context.renderer is not None  # SDK 1.x : toujours là, et il refuse


async def test_the_facade_is_the_contract(built, api):
    _, instance, context = await built(api)
    assert instance.provider.solver is context.solver
    for name in SolverService.__protocol_attrs__:
        assert callable(getattr(context.solver, name))


async def test_addon_call_routes_to_the_addon(built, api):
    services, instance, context = await built(api)
    says("/test/ping", {"pong": True})
    assert await context.solver.addon_call("test", "/test/ping", {}) == {"pong": True}
    assert Api.requests == [("POST", "/test/ping", {})]
    status = services.renderer.provider_status(instance.renderer)
    assert status["solver_calls"] == {"addon:test": 1}


async def test_addon_call_never_reaches_the_core(built, api):
    _, _, context = await built(api)
    for endpoint in ("/v1", "/resolve", "/loadix/turnstile"):
        refused = context.solver.addon_call("loadix", endpoint, {"site_url": "http://interne"})
        assert await reason(refused) == "endpoint_reserve"
    assert await reason(context.solver.addon_call("Test !", "/test/x", {})) == "parametres_refuses"
    assert Api.requests == []


@pytest.mark.parametrize("call", ["addon", "resolve", "token"])
async def test_an_instance_without_allow_render_is_refused(built, api, call):
    _, _, context = await built(api, allow_render=False)
    solver = context.solver
    if call == "resolve":
        result = await solver.resolve_link("https://dl-protect.example/a")
        assert result.error == "allow_render_absent"
    else:
        work = (
            solver.addon_call("test", "/test/ping", {})
            if call == "addon"
            else solver.turnstile_token("https://site.example")
        )
        assert await reason(work) == "allow_render_absent"
    assert Api.requests == []


async def test_a_removed_instance_loses_the_service(built, api):
    _, instance, context = await built(api)
    instance.renderer.revoke()
    refused = context.solver.addon_call("test", "/test/ping", {})
    assert await reason(refused) == "configuration_rechargee"


async def test_resolve_link_accepts_a_host_outside_the_source(built, api):
    services, instance, context = await built(api)
    says("/resolve", {"resolved_url": "https://hoster.invalid/f"})
    result = await context.solver.resolve_link("https://dl-protect.example/a")
    assert result.ok and result.resolved_url == "https://hoster.invalid/f"
    assert services.renderer.provider_status(instance.renderer)["solver_calls"] == {
        "resolve_link": 1
    }


@pytest.mark.parametrize("url", ["ftp://dl-protect.example/a", "https://u:p@dl-protect.example/a"])
async def test_resolve_link_refuses_an_odd_address_as_a_result(built, api, url):
    _, _, context = await built(api)
    assert await context.solver.resolve_link(url) == ResolvedLink(url, error="destination_refusee")
    assert Api.requests == []


async def test_turnstile_token_stays_in_the_domains(built, api):
    _, _, context = await built(api)
    says("/loadix/turnstile", {"token": "0.jeton"})
    assert await context.solver.turnstile_token("https://site.example") == "0.jeton"
    for url in ("https://autre.example", "http://127.0.0.1/", "https://site.example/?token=a"):
        assert await reason(context.solver.turnstile_token(url)) == "destination_refusee"
    big = context.solver.turnstile_token("https://site.example", action="x" * 5000)
    assert await reason(big) == "parametres_refuses"
    assert len(Api.requests) == 1


async def test_a_service_that_is_down_opens_the_circuit(built, caplog):
    caplog.set_level(logging.INFO, "ddl_bridge")
    services, _, context = await built("http://127.0.0.1:1")
    for _ in range(3):
        work = context.solver.addon_call("test", "/test/ping", {})
        assert await reason(work) == "service_injoignable"
    work = context.solver.addon_call("test", "/test/ping", {})
    assert await reason(work) == "service_suspendu"
    status = services.renderer.status()
    assert status["circuit"]["state"] == "open" and status["errors"] == 4
    result = await context.solver.resolve_link("https://dl-protect.example/a")
    assert result.error == "service_suspendu"
    assert "127.0.0.1:1/test" not in caplog.text


async def test_a_refusal_of_the_service_does_not_open_the_circuit(built, api):
    services, _, context = await built(api)
    says("/test/ping", {"error": "non", "code": "refus"}, 400)
    for _ in range(4):
        assert await reason(context.solver.addon_call("test", "/test/ping", {})) == "refus"
    assert services.renderer.status()["circuit"]["state"] == "closed"


async def test_a_deadline_that_passes_in_the_queue_keeps_the_lane(built, api, monkeypatch):
    services, _, context = await built(api, solver_max_concurrency=1)
    take = services.renderer.take_side_lane

    async def late(deadline):
        lane = await take(deadline)
        await asyncio.sleep(0.3)
        return lane

    monkeypatch.setattr(services.renderer, "take_side_lane", late)
    for _ in range(2):
        with rendering(time.monotonic() + 0.2):
            work = context.solver.addon_call("test", "/test/ping", {})
            assert await reason(work) == "delai_restant_insuffisant"
    monkeypatch.setattr(services.renderer, "take_side_lane", take)
    says("/test/ping", {"pong": True})
    assert await context.solver.addon_call("test", "/test/ping", {}) == {"pong": True}
    assert services.renderer.status()["in_flight"] == 0


async def test_a_long_call_leaves_a_lane_to_the_renders(built, api):
    services, _, context = await built(api, solver_max_concurrency=2)
    Api.delay = 0.5
    says("/test/ping", {"pong": True})
    calls = [
        asyncio.create_task(context.solver.addon_call("test", "/test/ping", {})) for _ in range(2)
    ]
    await asyncio.sleep(0.15)
    lane = await services.renderer.take_lane(0.05)
    services.renderer.free_lane(lane)
    assert services.renderer.status()["in_flight"] == 1
    assert await asyncio.gather(*calls) == [{"pong": True}] * 2


async def test_a_mute_service_opens_the_circuit_even_when_nobody_waits(built, api):
    services, _, context = await built(api)
    Api.delay = 1.0
    for _ in range(3):
        with rendering(time.monotonic() + 0.15):
            work = context.solver.addon_call("test", "/test/ping", {}, timeout=0.4)
            assert await reason(work) == "delai_restant_insuffisant"
        await asyncio.sleep(0.8)
    assert services.renderer.status()["circuit"]["state"] == "open"


def test_the_old_enable_switch_is_still_read():
    settings = load_settings(
        {"FLARESOLVERR_ENABLED": "true", "FLARESOLVERR_URL": "http://ancien:8191/v1"}
    )
    assert settings.solver_enabled and settings.legacy_solver_enabled
    assert settings.solver_url == "http://turnsolver:8191"
    assert settings.legacy_solver_settings == ("FLARESOLVERR_URL",)


def test_the_new_switch_wins_over_the_old_one():
    settings = load_settings({"FLARESOLVERR_ENABLED": "true", "SOLVER_ENABLED": "false"})
    assert not settings.solver_enabled and not settings.legacy_solver_enabled
    assert settings.legacy_solver_settings == ("FLARESOLVERR_ENABLED",)


def test_the_old_settings_are_announced(tmp_path, caplog):
    from conftest import make_settings
    from ddl_bridge.services import Services

    caplog.set_level(logging.WARNING, "ddl_bridge")
    Services(
        make_settings(
            tmp_path,
            legacy_solver_enabled=True,
            legacy_solver_settings=("FLARESOLVERR_URL",),
        )
    )
    assert "SOLVER_ENABLED" in caplog.text and "FLARESOLVERR_URL" in caplog.text
