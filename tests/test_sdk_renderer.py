"""Synthetic controlled responses through the real registry, engine and resolver."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from conftest import catalog_provider
from ddl_bridge.net.http import Fetched
from ddl_bridge.resolve.renderer import MAX_HTML
from ddl_bridge.sdk import (
    InteractionRequired,
    ProviderContext,
    ProviderOperationError,
    Release,
    RenderFailure,
    SearchQuery,
)

EXAMPLE = Path(__file__).parents[1] / "examples/providers/example_render"
TURNSTILE = (Path(__file__).parent / "data/render_sdk/turnstile_422.json").read_bytes()


@pytest.fixture
async def configured(bridge_factory, tmp_path, monkeypatch):
    async def dns(*args):
        return ["93.184.216.34"]

    monkeypatch.setattr("ddl_bridge.net.safety.resolve_host", dns)
    from conftest import make_settings

    directory = make_settings(tmp_path).config_dir / "providers/example_render"
    shutil.copytree(EXAMPLE, directory)

    async def build(**overrides):
        settings = dict(
            flaresolverr_enabled=True,
            flaresolverr_proxy_url="http://127.0.0.1:0",
            flaresolverr_allowed_hosts=("catalog.example",),
            flaresolverr_timeout_ms=70,
            circuit_cooldown_seconds=0,
        )
        settings.update(overrides)
        entries = [
            {
                "id": "first",
                "type": "example_render",
                "enabled": True,
                "trusted": True,
                "allow_render": True,
                "config": {"catalog_url": "https://catalog.example/catalog"},
            },
            {
                "id": "second",
                "type": "example_render",
                "enabled": True,
                "trusted": True,
                "allow_render": True,
                "config": {"catalog_url": "https://other.example/catalog"},
            },
            catalog_provider(tmp_path, [], name="legacy"),
        ]
        bridge = await bridge_factory(entries, **settings)
        return bridge

    return build


def declare_visit(services, request) -> None:
    """Ce double ne fait passer aucun trafic : il déclare au filtre la page
    demandée, comme le ferait un navigateur qui l'emprunte."""
    host = urlsplit(json.loads(request.content)["url"]).hostname
    for lease in services.renderer.proxy._leases.values():
        lease.seen.add(host)


async def stub(client, handler):
    await client._client.aclose()

    async def streaming(request):
        response = handler(request)
        if asyncio.iscoroutine(response):
            response = await response
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=httpx.ByteStream(response.content),
        )

    client._client = httpx.AsyncClient(transport=httpx.MockTransport(streaming))


def page(url="https://catalog.example/catalog", text='<div data-catalog-app="javascript"></div>'):
    return Fetched(
        200, url, httpx.Headers({"Content-Type": "text/html"}), text.encode(), anonymous_get=True
    )


async def test_real_registry_search_direct_then_render(configured):
    b = await configured()
    services = b.services
    i = services.registry.get("first")
    legacy = services.registry.get("legacy")
    assert legacy is not None
    assert ProviderContext("old", {}, legacy.http, logging.getLogger("old")).renderer is None
    calls = []
    direct = True

    def site(request):
        return (
            httpx.Response(200, json={"results": [{"ref": "r", "title": "Film"}]})
            if direct
            else httpx.Response(200, text=page().text(), headers={"Content-Type": "text/html"})
        )

    def solver(request):
        calls.append(json.loads(request.content))
        declare_visit(services, request)
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "solution": {
                    "url": "https://catalog.example/catalog",
                    "status": 200,
                    "response": '<article data-ref="r" data-title="Film"></article>',
                },
            },
        )

    await stub(i.http, site)
    await stub(services.renderer.backend.http, solver)
    q = SearchQuery(text="Film")
    first = await services.engine.provider_results(i, q, refresh=True)
    assert first.report.ok and len(first.items) == 1 and not calls
    direct = False
    second = await services.engine.provider_results(i, q, refresh=True)
    assert second.report.ok and len(second.items) == 1
    # Le bridge impose son filtre : la demande le désigne, sans identifiants.
    assert len(calls) == 1
    assert set(calls[0]) == {"cmd", "url", "maxTimeout", "disableMedia", "proxy"}
    assert set(calls[0]["proxy"]) == {"url"}
    assert (await i.provider.context.renderer.capability(page().url)).allowed
    assert not (
        await services.registry.get("second").provider.context.renderer.capability(page().url)
    ).allowed


@pytest.mark.parametrize(
    "settings,expected",
    [
        ({"flaresolverr_enabled": False}, RenderFailure.DISABLED),
        # Restriction globale facultative : elle ne fait que réduire.
        ({"flaresolverr_allowed_hosts": ("other.example",)}, RenderFailure.DESTINATION_DENIED),
    ],
)
async def test_refused_config(configured, settings, expected):
    b = await configured(**settings)
    renderer = b.services.registry.get("first").provider.context.renderer
    assert (await renderer.render(page())).failure == expected


async def test_wider_global_restriction_is_narrowed_per_instance(configured):
    """Une restriction plus large que l'instance n'ouvre rien : le filtre de
    chaque rendu n'admet que les domaines de cette instance."""
    b = await configured(flaresolverr_allowed_hosts=("catalog.example", "other.example"))
    renderer = b.services.registry.get("first").renderer
    assert (await renderer.capability(page().url)).allowed
    assert not (await renderer.capability("https://other.example/")).allowed
    assert not renderer._filter_allows("other.example")


async def test_result_is_dropped_when_the_filter_is_bypassed(configured):
    b = await configured()

    def solver(request):  # répond sans rien avoir demandé au filtre
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "solution": {"url": page().url, "status": 200, "response": "<article/>"},
            },
        )

    await stub(b.services.renderer.backend.http, solver)
    result = await b.services.registry.get("first").renderer.render(page())
    assert result.failure == RenderFailure.UNSAFE_EGRESS and not result.content


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("redirect", RenderFailure.DESTINATION_DENIED),
        ("solver_error", RenderFailure.UNAVAILABLE),
        ("bad_json", RenderFailure.INVALID_RESPONSE),
        ("large", RenderFailure.TOO_LARGE),
        ("challenge", RenderFailure.HUMAN_VERIFICATION),
        ("timeout", RenderFailure.TIMEOUT),
    ],
)
async def test_solver_failures(configured, mode, expected):
    b = await configured()

    async def solver(request):
        declare_visit(b.services, request)
        if mode == "timeout":
            await asyncio.sleep(2)
        if mode == "bad_json":
            return httpx.Response(200, content=b"not-json")
        if mode == "solver_error":
            return httpx.Response(502)
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "solution": {
                    "url": "https://other.example/" if mode == "redirect" else page().url,
                    "status": 200,
                    "response": "x" * (MAX_HTML + 1)
                    if mode == "large"
                    else '<div class="cf-turnstile"></div>',
                },
            },
        )

    await stub(b.services.renderer.backend.http, solver)
    r = await b.services.registry.get("first").provider.context.renderer.render(page())
    assert r.failure == expected and not r.ok and not r.content and r.final_url is None


@pytest.mark.parametrize("stage", ["login", "links"])
async def test_turnstile_signal_real_engine(configured, stage):
    b = await configured()
    i = b.services.registry.get("first")
    mod = __import__(type(i.provider).__module__, fromlist=["api_json"])
    response = Fetched(
        422, page().url, httpx.Headers({"Content-Type": "application/json"}), TURNSTILE
    )

    async def fail(*args):
        return mod.api_json(response, stage)

    if stage == "login":
        i.provider.search = fail
        r = await b.services.engine.provider_results(i, SearchQuery(text="Film"), refresh=True)
        assert not r.report.ok and r.report.error_kind == "verification_required"
        assert r.report.interaction["http_status"] == 422 and r.report.interaction["stage"] == stage
        cached = await b.services.engine.provider_results(i, SearchQuery(text="Film"))
        assert not cached.report.ok
    else:
        i.provider.get_links = fail
        item = b.services.engine.store(
            Release(provider=i.id, ref="r", title="Film", name="Film", type="movie")
        )
        interactions = {}
        assert (
            await b.services.resolver.candidates(item, fresh=True, interactions=interactions) == []
        )
        assert interactions[item.id].http_status == 422
        assert interactions[item.id].stage == "links"
        assert item.id not in b.services.resolver._links


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (422, b'{"code":"validation_failed","errors":{"email":["bad"]}}', "validation_failed"),
        (403, b"{}", "forbidden"),
        (401, b"{}", "unauthorized"),
        (429, b"{}", "rate_limited"),
        (200, b"bad-json", "invalid_json"),
    ],
)
async def test_other_errors(configured, status, body, expected):
    b = await configured()
    i = b.services.registry.get("first")
    mod = __import__(type(i.provider).__module__, fromlist=["api_json"])
    with pytest.raises(ProviderOperationError) as e:
        mod.api_json(
            Fetched(status, page().url, httpx.Headers({"Retry-After": "42"}), body), "login"
        )
    assert e.value.signal.reason == expected
    if status == 429:
        assert e.value.signal.retry_after == 42
    if status == 401:
        with pytest.raises(InteractionRequired) as expired:
            mod.api_json(
                Fetched(401, page().url, httpx.Headers(), b"{}"), "links", session_expected=True
            )
        assert expired.value.signal.reason == "session_expired"


async def test_private_dns_and_untrusted_preflight(configured, monkeypatch):
    b = await configured()
    r = b.services.registry.get("first").provider.context.renderer

    async def private(*args):
        return ["169.254.169.254"]

    monkeypatch.setattr("ddl_bridge.net.safety.resolve_host", private)
    assert (await r.capability(page().url)).reason == RenderFailure.DESTINATION_DENIED
    assert (
        await r.render(page(text='<div class="cf-turnstile"></div>'))
    ).failure == RenderFailure.HUMAN_VERIFICATION
    response = page()
    response.anonymous_get = False
    assert (await r.render(response)).failure == RenderFailure.AUTHENTICATION_REQUIRED


async def test_session_origin_and_cookie_isolation(configured):
    from ddl_bridge.net.safety import BlockedDestination

    b = await configured()
    first = b.services.registry.get("first").http
    a, other_account = (first.session_for_origin(page().url) for _ in range(2))
    seen = []

    def app(request):
        seen.append(request.headers.get("cookie"))
        return httpx.Response(
            200, headers={"Set-Cookie": "session=synthetic-secret; Path=/; Secure"}
        )

    await stub(a, app)
    await stub(other_account, app)
    await a.get(page().url)
    await a.get(page().url)
    await other_account.get(page().url)
    assert seen == [None, "session=synthetic-secret", None]
    with pytest.raises(BlockedDestination):
        await a.get("http://catalog.example/catalog")  # another origin, same host


async def test_fixture_blocked_mirror_single_delivery(bridge_factory, tmp_path, rdt, monkeypatch):
    from ddl_bridge.sdk import InteractionSignal
    from test_rdt import grab, only, rdt_settings, release

    a = catalog_provider(tmp_path, [release()], "a")
    b = catalog_provider(tmp_path, [release(links=[{"url": "https://1fichier.com/?mirror"}])], "b")
    bridge = await bridge_factory([a, b], **rdt_settings(rdt))
    rdt.add_file(await grab(bridge))
    service = bridge.services.delivery
    row = only(service)
    primary = bridge.services.engine.load(row.release_id).release.provider

    async def blocked(*args):
        assert json.loads(TURNSTILE)["code"] == "validation_failed"
        raise InteractionRequired(
            InteractionSignal(stage="links", reason="human_verification", http_status=422)
        )

    monkeypatch.setattr(bridge.services.registry.get(primary).provider, "get_links", blocked)
    assert await service.process(row.post_url) == "submitted"
    await service.process(row.post_url)
    assert only(service).post_url == row.post_url and len(rdt.link_posts) == 1
    assert "turnstileToken" not in str(only(service))


async def test_cancelled_render_keeps_slot_until_transport_finishes(configured):
    b = await configured(flaresolverr_timeout_ms=2000)
    r = b.services.registry.get("first").provider.context.renderer
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def solver(request):
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        declare_visit(b.services, request)
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "solution": {
                    "url": page().url,
                    "status": 200,
                    "response": "<article>test</article>",
                },
            },
        )

    await stub(b.services.renderer.backend.http, solver)
    task = asyncio.create_task(r.render(page()))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    second = asyncio.create_task(r.render(page()))
    await asyncio.sleep(0.03)
    assert calls == 1
    release.set()
    assert (await second).ok and calls == 2


async def test_secret_epoch_invalidates_candidate_cache(configured):
    from ddl_bridge.sdk import Candidate

    b = await configured()
    i = b.services.registry.get("first")
    epoch = "first-digest"
    i.secrets = lambda: epoch
    item = b.services.engine.store(
        Release(provider=i.id, ref="r", title="Film", name="Film", type="movie")
    )

    async def links(*args):
        return [Candidate(url=f"https://catalog.example/{epoch}")]

    i.provider.get_links = links
    first = await b.services.resolver.candidates(item)
    assert first[0].url.endswith("first-digest")
    epoch = "second-digest"
    second = await b.services.resolver.candidates(item)
    assert second[0].url.endswith("second-digest")


async def test_typed_failure_redacts_fixture_secrets(configured, caplog):
    b = await configured()
    i = b.services.registry.get("first")
    mod = __import__(type(i.provider).__module__, fromlist=["api_json"])
    secret = "SYNTHETIC-PRIVATE-DO-NOT-LOG"
    payload = json.loads(TURNSTILE)
    payload["echo"] = secret
    response = Fetched(
        422,
        page().url,
        httpx.Headers({"Set-Cookie": f"session={secret}"}),
        json.dumps(payload).encode(),
    )

    async def blocked(*args):
        return mod.api_json(response, "login")

    i.provider.search = blocked
    result = await b.services.engine.provider_results(i, SearchQuery(text="Film"), refresh=True)
    assert result.report.interaction["http_status"] == 422
    assert secret not in json.dumps(result.report.public())
    assert secret not in caplog.text
    diagnostic = await b.client.get("/diagnostics.json", headers={"X-Api-Key": "admin-key"})
    assert diagnostic.status_code == 200 and secret not in diagnostic.text
