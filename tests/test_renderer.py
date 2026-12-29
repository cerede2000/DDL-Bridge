"""Rendu JavaScript par un FlareSolverr externe : domaines, SDK, erreurs.

Le service est un double local qui reproduit le contrat de FlareSolverr 3.5.2.
L'essai contre l'image réelle est ``lab/flaresolverr_test.sh``.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler

import httpx
import pytest
import yaml

from conftest import (
    browse_through,
    catalog_provider,
    make_settings,
    start_server,
    wait_until,
)
from ddl_bridge.config_reload import snapshot
from ddl_bridge.net.http import DomainLimiter, Fetched, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.profiles import Profile
from ddl_bridge.resolve.renderer import FlareSolverr, RenderService, rendering
from ddl_bridge.sdk import MediaType, Release, RenderFailure, SearchQuery
from ddl_bridge.services import Services

QUERY = SearchQuery(text="Film Test", media_type=MediaType.MOVIE)
HTML = '<html><i data-name="Film.Test.2026.VFF.1080p.WEB-DL"></i></html>'


class Flare(BaseHTTPRequestHandler):
    """Double de l'API : accueil, ``sessions.list`` et ``request.get``."""

    requests: list = []
    mode = "ok"
    html = HTML
    delay = 0.0
    final_url = ""
    active = 0
    peak = 0
    lock = threading.Lock()

    def log_message(self, *args):
        pass

    def reply(self, status: int, body: bytes):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def answer(self, status: int, payload: dict):
        self.reply(status, json.dumps(payload).encode())

    def do_GET(self):
        self.answer(200, {"msg": "FlareSolverr is ready!", "version": "3.5.2"})

    def do_POST(self):
        cls = type(self)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if cls.mode == "not_flaresolverr":
            return self.reply(200, b"<html>une autre application</html>")
        if body["cmd"] == "sessions.list":
            return self.answer(200, {"status": "ok", "sessions": [], "version": "3.5.2"})
        cls.requests.append(body)
        with cls.lock:
            cls.active += 1
            cls.peak = max(cls.peak, cls.active)
        try:
            time.sleep(cls.delay)
        finally:
            with cls.lock:
                cls.active -= 1
        url = body["url"]
        # Le navigateur demande la page au filtre du bridge, comme le vrai.
        fetched = b"" if cls.mode == "ignores_proxy" else browse_through(body)
        if cls.mode == "error":
            return self.answer(500, {"status": "error", "message": "Error: navigation impossible"})
        if cls.mode == "timeout":
            message = "Error: Error solving the challenge. Timeout after 1.0 seconds."
            return self.answer(500, {"status": "error", "message": message})
        if cls.mode == "blocked":
            message = "Error: Cloudflare has blocked this request."
            return self.answer(500, {"status": "error", "message": message})
        if cls.mode == "garbage":
            return self.reply(200, b"ok")
        if cls.mode == "contract":
            return self.answer(200, {"status": "ok"})
        html = cls.html
        if "ddl-render-check.invalid" in url:
            page = fetched.decode()
            found = re.search(r"textContent='(\w+)'\+'-'\+'(\w+)'", page)
            ran = cls.mode != "no_js" and found
            html = f"<div id=r>{found[1]}-{found[2]}</div>" if ran else page
        message = "Challenge solved!" if cls.mode == "solved" else "Challenge not detected!"
        solution = {"url": cls.final_url or url, "status": 200, "response": html, "cookies": []}
        self.answer(200, {"status": "ok", "message": message, "solution": solution})


class Site(BaseHTTPRequestHandler):
    """La page que le fournisseur veut lire, en HTTP direct."""

    requests: list = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).requests.append((self.path, dict(self.headers)))
        status, body = 200, b"<noscript>JavaScript requis</noscript>"
        headers = {"Content-Type": "text/html; charset=utf-8"}
        if self.path.startswith("/status/"):
            status = int(self.path.rsplit("/", 1)[1])
        elif self.path == "/captcha":
            body = b'<div class="cf-turnstile" data-sitekey="x"></div>'
        elif self.path == "/login":
            body = b'<form><input type="password" name="p"></form>'
        elif self.path == "/cookie":
            headers["Set-Cookie"] = "session=secret-de-session; path=/"
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def flare():
    Flare.requests, Flare.mode, Flare.html = [], "ok", HTML
    Flare.delay, Flare.final_url, Flare.active, Flare.peak = 0.0, "", 0, 0
    server, url = start_server(Flare)
    yield f"{url}/v1"
    server.shutdown()
    server.server_close()


@pytest.fixture
def site():
    Site.requests = []
    server, url = start_server(Site)
    yield url
    server.shutdown()
    server.server_close()


PLUGIN = '''
import re

from pydantic import BaseModel, ConfigDict

from ddl_bridge.sdk import MediaType, Provider, ProviderError, Release


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    cookie_first: bool = False
    fallback: str = ""  # page lue en HTTP direct quand le rendu n'aboutit pas
    strict: bool = False  # lève au lieu de rendre une liste vide


class JsProvider(Provider):
    """N'utilise que le SDK. Volontairement naïf : un rendu impossible lui fait
    rendre une liste vide, que le bridge ne doit pas tenir pour une réponse."""

    config_model = Config
    seen: list = []

    async def search(self, query):
        result = await self.renderer.render(await self._page())
        self.seen.append(result)
        if self.config.cookie_first:
            await self.http.get(self.config.url.rsplit("/", 1)[0] + "/cookie")
        if not result.ok and self.config.fallback:
            response = await self.http.get(self.config.fallback)
            if response.status >= 400:
                raise ProviderError("repli refusé")
        if not result.ok and self.config.strict:
            raise ProviderError("rendu impossible")
        return [
            Release(ref=name, name=name, title="Film Test", type=MediaType.MOVIE, year=2026)
            for name in re.findall(r'data-name="([^"]+)"', result.text())
        ]

    async def _page(self):
        """Le GET anonyme dont le rendu a besoin."""
        self.http.clear_cookies()
        return await self.http.get(self.config.url, max_bytes=512 * 1024, truncate=True)

    async def get_links(self, release):
        result = await self.renderer.render(await self._page())
        self.seen.append(result)
        if not result.ok and self.config.strict:
            raise ProviderError("rendu impossible")
        return []
'''


def js_provider(tmp_path, url: str, name: str = "js", host: str = "127.0.0.1", **extra) -> dict:
    target = tmp_path / "config" / "providers" / "js_plugin"
    target.mkdir(parents=True, exist_ok=True)
    (target / "provider.py").write_text(PLUGIN, encoding="utf-8")
    manifest = {
        "sdk_version": "1.1",
        "id": "js_plugin",
        "name": "Essai de rendu",
        "version": "1.0.0",
        "entrypoint": "provider:JsProvider",
        "capabilities": ["search"],
        "domains": [],
        "timeout_seconds": 5,
    }
    (target / "manifest.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return {
        "id": name,
        "type": "js_plugin",
        "enabled": True,
        "trusted": True,
        "private_hosts": [host],
        "allow_render": True,
        "config": {
            "url": url,
            **{k: extra.pop(k) for k in ("cookie_first", "fallback", "strict") if k in extra},
        },
        **extra,
    }


def solver_settings(endpoint: str, **extra) -> dict:
    return {
        "flaresolverr_enabled": True,
        "flaresolverr_url": endpoint,
        "flaresolverr_timeout_ms": 3000,
        "flaresolverr_proxy_url": "http://127.0.0.1:0",
        **extra,
    }


async def search(services, name: str = "js"):
    result = await services.engine.search(Profile(), QUERY, refresh=True)
    report = next(r for r in result.reports if r.provider == name)
    return result, report


def seen(services, name: str = "js"):
    return services.registry.get(name).provider.seen[-1]


def detail(services, name: str = "js") -> str:
    scoped = services.registry.get(name).renderer
    return services.renderer.provider_status(scoped)["last"]["detail"]


def anonymous(url: str, body: bytes = b"<noscript>JavaScript</noscript>") -> Fetched:
    """Une réponse directe telle qu'un fournisseur la remettrait au rendu."""
    headers = httpx.Headers({"Content-Type": "text/html"})
    return Fetched(200, url, headers, body, anonymous_get=True)


def service_for(endpoint: str, **backend) -> RenderService:
    return RenderService(
        FlareSolverr(endpoint, **backend),
        proxy_url="http://127.0.0.1:0",
        limiter=DomainLimiter(),
    )


async def test_search_renders_through_the_sdk(bridge_factory, tmp_path, flare, site):
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search", cookie_first=True)], **solver_settings(flare)
    )
    result, report = await search(bridge.services)
    assert report.status == "ok"
    assert [g.primary.release.name for g in result.groups] == ["Film.Test.2026.VFF.1080p.WEB-DL"]
    [sent] = Flare.requests
    # Ni cookie, ni en-tête, ni session : seulement l'adresse et les bornes.
    assert set(sent) == {"cmd", "url", "maxTimeout", "disableMedia", "proxy"}
    assert set(sent["proxy"]) == {"url"}
    assert sent["cmd"] == "request.get" and sent["url"] == f"{site}/search"
    assert sent["maxTimeout"] <= 3000
    assert "secret-de-session" not in json.dumps(Flare.requests)
    status = bridge.services.renderer.status()
    assert status["requests"] == status["rendered"] == 1
    assert status["circuit"]["state"] == "closed"


async def test_without_renderer_an_empty_answer_is_not_no_result(bridge_factory, tmp_path, site):
    bridge = await bridge_factory([js_provider(tmp_path, f"{site}/search")])
    result, report = await search(bridge.services)
    assert seen(bridge.services).failure is RenderFailure.DISABLED
    assert (report.status, report.error) == ("error", "rendu_refuse")
    assert result.partial
    assert not bridge.services.renderer.enabled


async def test_provider_without_allow_render_is_refused(bridge_factory, tmp_path, flare, site):
    entry = js_provider(tmp_path, f"{site}/search", allow_render=False)
    bridge = await bridge_factory([entry], **solver_settings(flare))
    await search(bridge.services)
    assert seen(bridge.services).failure is RenderFailure.INSTANCE_DENIED
    assert Flare.requests == []


async def test_a_provider_cannot_render_another_providers_domain(
    bridge_factory, tmp_path, flare, site
):
    other = site.replace("127.0.0.1", "localhost")
    first = js_provider(tmp_path, f"{site}/search")
    second = js_provider(tmp_path, f"{other}/search", name="voisin", host="localhost")
    bridge = await bridge_factory([first, second], **solver_settings(flare))
    providers = bridge.services.registry
    refused = await providers.get("js").renderer.render(anonymous(f"{other}/search"))
    assert refused.failure is RenderFailure.DESTINATION_DENIED
    assert Flare.requests == []
    await search(bridge.services)
    assert seen(bridge.services, "voisin").ok
    assert [r["url"] for r in Flare.requests if "localhost" in r["url"]] == [f"{other}/search"]
    renderer = bridge.services.renderer
    assert renderer.provider_status(providers.get("js").renderer)["domains"] == ["127.0.0.1"]
    assert renderer.provider_status(providers.get("voisin").renderer)["domains"] == ["localhost"]


@pytest.mark.parametrize(
    ("restriction", "allowed"), [("127.0.0.1", True), ("autre.example", False)]
)
async def test_global_restriction_only_narrows(
    bridge_factory, tmp_path, flare, site, restriction, allowed
):
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search")],
        **solver_settings(flare, flaresolverr_allowed_hosts=restriction),
    )
    await search(bridge.services)
    assert seen(bridge.services).ok is allowed
    assert bool(Flare.requests) is allowed


def test_effective_domains_are_an_intersection():
    service = RenderService(allowed_hosts=("a.example.org", "example.net", "ailleurs.test"))
    policy = HostPolicy(("example.org", "cdn.example.net"))
    assert service.domains(policy) == ["cdn.example.net", "a.example.org"]
    assert RenderService().domains(policy) == ["example.org", "cdn.example.net"]
    assert RenderService().domains(HostPolicy(())) == []


@pytest.mark.parametrize(
    ("path", "status", "kind"),
    [
        ("/status/401", RenderFailure.AUTHENTICATION_REQUIRED, "auth"),
        ("/status/403", RenderFailure.HTTP_ERROR, "forbidden"),
        ("/status/429", RenderFailure.RATE_LIMITED, "rate_limited"),
        ("/captcha", RenderFailure.HUMAN_VERIFICATION, "verification_required"),
    ],
)
async def test_refusals_never_reach_the_browser(
    bridge_factory, tmp_path, flare, site, path, status, kind
):
    bridge = await bridge_factory([js_provider(tmp_path, site + path)], **solver_settings(flare))
    _, report = await search(bridge.services)
    assert seen(bridge.services).failure is status
    assert report.error_kind == kind
    assert not report.ok
    assert Flare.requests == []


async def test_human_verification_is_reported_and_others_continue(
    bridge_factory, tmp_path, flare, site
):
    entry = {"name": "Film.Test.2026.MULTI.720p.WEB-DL", "id": "a", "links": [], "year": 2026}
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/captcha"), catalog_provider(tmp_path, [entry])],
        **solver_settings(flare),
    )
    result, report = await search(bridge.services)
    assert report.status == "verification_required"
    assert report.interaction["reason"] == "human_verification"
    assert [g.primary.release.provider for g in result.groups] == ["catalogue"]


async def test_a_challenge_solved_by_the_service_is_discarded(
    bridge_factory, tmp_path, flare, site
):
    Flare.mode = "solved"
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search")], **solver_settings(flare)
    )
    result, report = await search(bridge.services)
    assert seen(bridge.services).failure is RenderFailure.HUMAN_VERIFICATION
    assert report.status == "verification_required"
    assert result.groups == []


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("error", RenderFailure.UNAVAILABLE),
        ("timeout", RenderFailure.TIMEOUT),
        ("blocked", RenderFailure.HTTP_ERROR),
        ("garbage", RenderFailure.INVALID_RESPONSE),
        ("contract", RenderFailure.INVALID_RESPONSE),
        ("ignores_proxy", RenderFailure.UNSAFE_EGRESS),
    ],
)
async def test_service_answers_are_typed(bridge_factory, tmp_path, flare, site, mode, status):
    Flare.mode = mode
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search")], **solver_settings(flare)
    )
    result, report = await search(bridge.services)
    assert seen(bridge.services).failure is status
    assert not report.ok and result.partial


async def test_unreachable_service_never_blames_the_provider(bridge_factory, tmp_path, site):
    entry = {"name": "Film.Test.2026.MULTI.720p.WEB-DL", "id": "a", "links": [], "year": 2026}
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search"), catalog_provider(tmp_path, [entry])],
        **solver_settings("http://127.0.0.1:1/v1"),
    )
    services = bridge.services
    for _ in range(4):
        result, report = await search(services)
        assert (report.error, report.error_kind) == ("rendu_indisponible", "renderer")
        assert [g.primary.release.provider for g in result.groups] == ["catalogue"]
    assert services.engine.breaker.state("js")["state"] == "closed"
    # Le service, lui, est suspendu après trois échecs.
    assert services.renderer.status()["circuit"]["state"] == "open"
    assert detail(services) == "service_suspendu"


async def test_slow_service_is_a_timeout_not_an_empty_answer(bridge_factory, tmp_path, flare, site):
    Flare.delay = 2.5
    entry = js_provider(tmp_path, f"{site}/search", timeout_seconds=2)
    bridge = await bridge_factory([entry], **solver_settings(flare))
    _, report = await search(bridge.services)
    assert not report.ok
    assert report.error_kind == "renderer"
    assert bridge.services.engine.breaker.state("js")["consecutive_failures"] == 0


async def test_redirect_outside_the_policy_is_refused(bridge_factory, tmp_path, flare, site):
    Flare.final_url = "https://ailleurs.example/page"
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search")], **solver_settings(flare)
    )
    result, _ = await search(bridge.services)
    refused = seen(bridge.services)
    assert refused.failure is RenderFailure.DESTINATION_DENIED
    assert refused.content == b"" and refused.final_url is None
    assert result.groups == []


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "data:text/html,<script>1</script>",
        "http://user:secret@127.0.0.1/",
        "http://127.0.0.1/s?sid=123",
        "http://127.0.0.1/s?access_token=abc",
        "http://127.0.0.1/s#fragment",
    ],
)
async def test_destination_rules_apply_to_rendering(bridge_factory, tmp_path, flare, site, url):
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search")], **solver_settings(flare)
    )
    renderer = bridge.services.registry.get("js").renderer
    assert not (await renderer.capability(url)).allowed
    refused = await renderer.render(anonymous(url))
    assert refused.failure is RenderFailure.DESTINATION_DENIED
    assert Flare.requests == []


async def test_an_ordinary_search_parameter_is_accepted(bridge_factory, tmp_path, flare, site):
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search?q=film&page=2")], **solver_settings(flare)
    )
    await search(bridge.services)
    assert seen(bridge.services).ok


async def test_the_service_itself_is_not_a_destination(bridge_factory, tmp_path, flare, site):
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search")], **solver_settings(flare)
    )
    renderer = bridge.services.registry.get("js").renderer
    assert (await renderer.render(anonymous(flare))).failure is RenderFailure.DESTINATION_DENIED
    assert detail(bridge.services) == "adresse_du_service"
    assert Flare.requests == []


async def test_a_response_obtained_with_cookies_is_not_rendered(
    bridge_factory, tmp_path, flare, site
):
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search")], **solver_settings(flare)
    )
    instance = bridge.services.registry.get("js")
    await instance.http.get(f"{site}/cookie")
    page = await instance.http.get(f"{site}/search")
    refused = await instance.renderer.render(page)
    assert refused.failure is RenderFailure.AUTHENTICATION_REQUIRED
    assert Flare.requests == []


async def test_concurrency_is_shared_between_providers(bridge_factory, tmp_path, flare, site):
    Flare.delay = 0.2
    entries = [js_provider(tmp_path, f"{site}/search", name=f"js{i}") for i in range(3)]
    bridge = await bridge_factory(entries, **solver_settings(flare))
    await bridge.services.engine.search(Profile(), QUERY, refresh=True)
    assert len(Flare.requests) == 3
    assert Flare.peak == 1


def write_providers(path, providers: list[dict]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(yaml.safe_dump({"providers": providers}), encoding="utf-8")
    temporary.replace(path)


async def test_domains_follow_providers_yaml(tmp_path, flare, site):
    other = site.replace("127.0.0.1", "localhost")
    path = tmp_path / "config" / "providers.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    first = js_provider(tmp_path, f"{site}/search")
    write_providers(path, [first])
    settings = make_settings(tmp_path, demo=False, **solver_settings(flare))
    services = Services(settings)
    await services.registry.start()
    try:
        await search(services)
        before = services.registry.get("js")
        assert before.provider.seen[-1].ok

        # Le domaine change : l'ancienne autorisation ne vaut plus.
        changed = js_provider(tmp_path, f"{other}/search", host="localhost")
        write_providers(path, [changed])
        assert await services.reload_configuration(snapshot(settings.config_dir))
        late = await before.renderer.render(anonymous(f"{site}/search"))
        assert late.failure is RenderFailure.INSTANCE_DENIED
        after = services.registry.get("js")
        assert not after.renderer.allows(f"{site}/search")
        assert after.renderer.allows(f"{other}/search")

        # Le fournisseur est désactivé : plus aucune autorisation.
        write_providers(path, [{**changed, "enabled": False}])
        assert await services.reload_configuration(snapshot(settings.config_dir))
        assert services.registry.get("js") is None
        gone = await after.renderer.render(anonymous(f"{other}/search"))
        assert gone.failure is RenderFailure.INSTANCE_DENIED
        assert len(Flare.requests) == 1
    finally:
        await services.close()


async def test_self_test_distinguishes_each_step(flare):
    service = service_for(flare)
    try:
        result = await service.self_test()
        assert result["ok"], result
        assert [s["step"] for s in result["steps"]] == [
            "dns",
            "connexion",
            "api",
            "filtre",
            "rendu",
            "javascript",
        ]
        Flare.mode = "no_js"
        result = await service.self_test()
        assert not result["ok"]
        assert result["steps"][-1] == {
            "step": "javascript",
            "ok": False,
            "detail": "script non exécuté",
        }
        # Un service qui n'emprunte pas le filtre du bridge est refusé.
        Flare.mode = "ignores_proxy"
        result = await service.self_test()
        assert [(s["step"], s["ok"]) for s in result["steps"]][-1] == ("filtre", False)
        # Une page d'accueil en 200 ne suffit pas à prouver l'API.
        Flare.mode = "not_flaresolverr"
        result = await service.self_test()
        assert [(s["step"], s["ok"]) for s in result["steps"]][-1] == ("api", False)
    finally:
        await service.close()


@pytest.mark.parametrize(
    ("endpoint", "failed"),
    [("http://service-inexistant.invalid:8191/v1", "dns"), ("http://127.0.0.1:1/v1", "connexion")],
)
async def test_self_test_names_the_failing_step(endpoint, failed):
    service = service_for(endpoint)
    try:
        result = await service.self_test()
        assert not result["ok"]
        assert result["steps"][-1]["step"] == failed
    finally:
        await service.close()


async def test_deadline_shortens_the_browser_budget(flare, site):
    service = service_for(flare, timeout_ms=20000)
    policy = HostPolicy((), frozenset({"127.0.0.1"}))
    http = SafeHttp(policy)
    scoped = service.scoped("x", policy, True)
    try:
        page = await http.get(f"{site}/search")
        with rendering(time.monotonic() + 2.5):
            assert (await scoped.render(page)).ok
        assert Flare.requests[-1]["maxTimeout"] <= 2200
        with rendering(time.monotonic() + 0.5):
            short = await scoped.render(page)
        assert short.failure is RenderFailure.TIMEOUT
        assert len(Flare.requests) == 1
        assert service.status()["circuit"]["state"] == "closed"
    finally:
        await http.close()
        await service.close()


async def test_a_cancelled_render_holds_its_lane_but_loses_the_network(flare, site):
    service = service_for(flare, timeout_ms=5000)
    policy = HostPolicy((), frozenset({"127.0.0.1"}))
    http = SafeHttp(policy)
    scoped = service.scoped("x", policy, True)
    Flare.delay = 1.0
    try:
        page = await http.get(f"{site}/search")
        task = asyncio.ensure_future(scoped.render(page))
        await wait_until(lambda: bool(Flare.requests))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Le navigateur distant tourne encore : sa place reste prise, mais plus
        # rien ne passe par le filtre pour lui.
        assert service.in_flight == 1 and service.proxy._leases == {}
        await wait_until(lambda: service.in_flight == 0)
        Flare.delay = 0.0
        assert (await scoped.render(page)).ok
    finally:
        await http.close()
        await service.close()


async def test_changed_secrets_drop_the_session(bridge_factory, tmp_path, flare, site):
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search", cookie_first=True)], **solver_settings(flare)
    )
    services = bridge.services
    await search(services)
    instance = services.registry.get("js")
    assert dict(instance.http._client.cookies) == {"session": "secret-de-session"}
    instance.secrets = lambda: "autre-empreinte"
    services.engine._check_credentials(instance)
    assert dict(instance.http._client.cookies) == {}


async def test_console_shows_and_tests_the_renderer(bridge_factory, tmp_path, flare, site):
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search")], **solver_settings(flare)
    )
    await search(bridge.services)
    login = await bridge.client.post("/admin/api/login", json={"key": "admin-key"})
    headers = {"x-csrf-token": login.json()["csrf"], "origin": "http://bridge.test"}
    tested = await bridge.client.post(
        "/admin/api/renderer/test", json={"confirm": True}, headers=headers
    )
    assert tested.json()["ok"], tested.text
    dashboard = (await bridge.client.get("/admin/api/dashboard")).json()["renderer"]
    assert dashboard["last_check"]["ok"] and dashboard["rendered"] == 1
    [provider] = (await bridge.client.get("/admin/api/providers")).json()["providers"]
    assert provider["renderer"]["domains"] == ["127.0.0.1"]
    export = (await bridge.client.get("/admin/api/export")).text
    assert f"{site}/search?" not in export and "secret-de-session" not in export
    refused = await bridge.client.post("/admin/api/renderer/test", json={"confirm": True})
    assert refused.status_code in (401, 403)


async def test_command_line_probe(tmp_path, flare, site, capsys):
    from ddl_bridge.__main__ import _renderer_test

    path = tmp_path / "config" / "providers.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_providers(path, [js_provider(tmp_path, f"{site}/search")])
    settings = make_settings(tmp_path, demo=False, **solver_settings(flare))
    assert await _renderer_test(settings, None, None) == 0
    assert await _renderer_test(settings, "js", f"{site}/search") == 0
    assert await _renderer_test(settings, "js", "https://ailleurs.example/") == 1
    out = capsys.readouterr().out
    assert "javascript" in out and "rendu autorisé   js : 127.0.0.1" in out
    assert "destination_denied" in out


# -- constats de la revue de sécurité ---------------------------------------


def stored(services, name: str = "js"):
    return services.engine.store(
        Release(provider=name, ref="a", name="Film.Test.2026", title="Film Test", type="movie")
    )


@pytest.mark.parametrize("strict", [False, True])
async def test_links_lost_to_the_renderer_are_neither_kept_nor_blamed(
    bridge_factory, tmp_path, site, strict
):
    entry = js_provider(tmp_path, f"{site}/search", strict=strict)
    bridge = await bridge_factory([entry], **solver_settings("http://127.0.0.1:1/v1"))
    services = bridge.services
    item = stored(services)
    for _ in range(4):
        links, settled, signal = await services.resolver._ask(services.registry.get("js"), item)
        assert (links, settled, signal) == ([], False, None)
    assert services.resolver._links == {} and services.resolver._failures == {}


async def test_human_verification_while_listing_links(bridge_factory, tmp_path, flare, site):
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/captcha")], **solver_settings(flare)
    )
    services = bridge.services
    links, _, signal = await services.resolver._ask(services.registry.get("js"), stored(services))
    assert links == [] and signal.stage == "links"
    assert signal.reason == "human_verification"


async def test_a_refusal_seen_by_the_provider_is_not_hidden(bridge_factory, tmp_path, site):
    entry = js_provider(tmp_path, f"{site}/search", fallback=f"{site}/status/401")
    bridge = await bridge_factory([entry])
    _, report = await search(bridge.services)
    assert report.error_kind == "auth"
    assert bridge.services.engine.breaker.state("js")["state"] == "open"


async def test_a_dead_site_is_not_blamed_on_the_renderer(bridge_factory, tmp_path, flare):
    entry = js_provider(tmp_path, "http://127.0.0.1:1/page", strict=True)
    bridge = await bridge_factory([entry], **solver_settings(flare))
    _, report = await search(bridge.services)
    assert report.error_kind != "renderer"
    assert bridge.services.engine.breaker.state("js")["consecutive_failures"] == 1
    assert bridge.services.renderer.status()["circuit"]["consecutive_failures"] == 0


async def test_a_frozen_service_opens_its_circuit(bridge_factory, tmp_path, flare, site):
    Flare.delay = 4.0
    entry = js_provider(tmp_path, f"{site}/search", timeout_seconds=2.5)
    bridge = await bridge_factory([entry], **solver_settings(flare, flaresolverr_timeout_ms=20000))
    for _ in range(3):
        await search(bridge.services)
    assert bridge.services.renderer.status()["circuit"]["state"] == "open"
    started = time.monotonic()
    await search(bridge.services)
    assert time.monotonic() - started < 1.0
    assert bridge.services.engine.breaker.state("js")["state"] == "closed"


@pytest.mark.parametrize("mode", ["huge", "error"])
async def test_one_bad_page_does_not_suspend_rendering(bridge_factory, tmp_path, flare, site, mode):
    if mode == "huge":
        Flare.html = "x" * (5 * 1024 * 1024)
    else:
        Flare.mode = "error"
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search")], **solver_settings(flare)
    )
    for _ in range(5):
        await search(bridge.services)
    expected = RenderFailure.TOO_LARGE if mode == "huge" else RenderFailure.UNAVAILABLE
    assert seen(bridge.services).failure is expected
    assert bridge.services.renderer.status()["circuit"]["state"] == "closed"


async def test_a_login_page_from_the_browser_is_not_an_answer(
    bridge_factory, tmp_path, flare, site
):
    Flare.final_url = f"{site}/login"
    Flare.html = '<form><input type="password" name="p"></form>'
    bridge = await bridge_factory(
        [js_provider(tmp_path, f"{site}/search")], **solver_settings(flare)
    )
    _, report = await search(bridge.services)
    assert detail(bridge.services) == "session_non_transmise"
    assert (report.error, report.error_kind) == ("rendu_indisponible", "renderer")
    assert bridge.services.engine.breaker.state("js")["state"] == "closed"


async def test_the_final_address_is_resolved_again(bridge_factory, tmp_path, flare, site):
    # « localhost » est un domaine autorisé, mais pas une destination privée
    # déclarée : le navigateur ne doit rien en rapporter.
    Flare.final_url = "http://localhost/interne"
    entry = js_provider(tmp_path, f"{site}/search", domains=["localhost"])
    bridge = await bridge_factory([entry], **solver_settings(flare))
    await search(bridge.services)
    assert seen(bridge.services).failure is RenderFailure.DESTINATION_DENIED
    assert detail(bridge.services) == "apres_redirection_adresse_interdite"


async def test_a_render_that_is_not_allowed_is_shown(flare):
    service = service_for(flare)
    scoped = service.scoped("source", HostPolicy(("example.org",)), True)
    scoped.note_refusal("https://protecteur.example/page")
    scoped.note_refusal("https://example.org/page")  # permis : rien à signaler
    assert sum(service.provider_status(scoped)["refusals"].values()) == 1
    await service.close()
