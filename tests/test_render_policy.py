"""Politique de rendu d'une instance : pages désignées, attente du navigateur et
widgets Turnstile à clé d'essai."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from ddl_bridge.net import safety
from ddl_bridge.net.http import DomainLimiter, Fetched
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.providers.registry import ProviderRegistry
from ddl_bridge.resolve.pages import only_test_turnstile
from ddl_bridge.resolve.render_proxy import Lease, RenderProxy
from ddl_bridge.resolve.renderer import (
    FlareSolverr,
    Outcome,
    RenderRules,
    RenderService,
    Verdict,
)
from ddl_bridge.sdk import RenderFailure

PAGE = "https://recette.example/inter/a"
RULES = RenderRules(("https://recette.example/inter/",))

TEST_WIDGET = '<div class="cf-turnstile" data-sitekey="1x00000000000000000000AA"></div>'
INVISIBLE = "<script>turnstile.render('#c', {sitekey: '1x00000000000000000000BB'})</script>"


class Browser:
    host, port, timeout_ms, concurrency = "solver.example", 8191, 20000, 1

    def __init__(self, html: str = "<p>rendu</p>", final: str = "") -> None:
        self.html, self.final = html, final
        self.calls: list[tuple[str, int, dict]] = []
        self.service: RenderService | None = None

    async def request(self, url, budget, grace=5.0, proxy="", **extra):
        self.calls.append((url, budget, extra))
        for lease in self.service.proxy._leases.values():
            lease.seen.add("recette.example")
        return Outcome(Verdict.OK, url=self.final or url, html=self.html)

    async def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    async def resolve(*args):
        return ["93.184.216.34"]

    monkeypatch.setattr(safety, "resolve_host", resolve)


@pytest.fixture
async def renderers():
    services: list[RenderService] = []

    def build(rules: RenderRules, browser: Browser | None = None):
        browser = browser or Browser()
        service = RenderService(browser, proxy_host="127.0.0.1", limiter=DomainLimiter())
        browser.service = service
        services.append(service)
        policy = HostPolicy(("recette.example",))
        return service.scoped("recette", policy, True, rules), browser

    yield build
    for service in services:
        await service.close()


def fetched(url: str = PAGE, html: str = "<div id='shell'></div>") -> Fetched:
    return Fetched(
        200,
        url,
        httpx.Headers({"content-type": "text/html"}),
        html.encode(),
        anonymous_get=True,
    )


@pytest.mark.parametrize(
    ("url", "eligible"),
    [
        ("https://recette.example/inter/a", True),
        ("https://recette.example/inter/a?edition=12", True),
        ("https://RECETTE.example:443/inter/a", True),
        ("https://recette.example/inter", False),
        ("https://recette.example/interne", False),
        ("https://recette.example/autre/inter/a", False),
        ("http://recette.example/inter/a", False),
        ("https://recette.example:8443/inter/a", False),
        ("https://autre.example/inter/a", False),
        ("https://recette.example/inter/../compte", False),
        ("https://recette.example/inter/%2e%2e/compte", False),
        ("https://recette.example/inter/..%2fcompte", False),
        ("https://recette.example/inter/a%5cb", False),
    ],
)
def test_only_the_designated_pages(url, eligible):
    assert RULES.eligible(url) is eligible


@pytest.mark.parametrize("path", ["..;/compte", "%2e%2e;x/compte", "%252e%252e/compte", "a/.;/b"])
def test_disguised_dot_segments_do_not_leave_a_prefix(path):
    rules = RenderRules(("https://recette.example/inter/",))
    assert not rules.eligible(f"https://recette.example/inter/{path}")


def test_status_counts_the_pages_without_showing_them(renderers):
    renderer, _ = renderers(RULES)
    status = renderer.service.provider_status(renderer)
    assert status["pages"] == len(RULES.pages)
    assert not any(page in str(status) for page in RULES.pages)


def test_an_exact_page_is_not_a_prefix():
    rules = RenderRules(("https://recette.example/page",))
    assert rules.eligible("https://recette.example/page")
    assert not rules.eligible("https://recette.example/page/autre")
    assert RenderRules().eligible("https://ailleurs.example/x")


@pytest.mark.parametrize(
    ("html", "tolerated"),
    [
        (TEST_WIDGET, True),
        (INVISIBLE, True),
        # La clé « toujours refusée » et la clé interactive restent des défis.
        (TEST_WIDGET.replace("1x00000000000000000000AA", "3x00000000000000000000FF"), False),
        (TEST_WIDGET.replace("1x00000000000000000000AA", "2x00000000000000000000AB"), False),
        # Une vraie clé, seule ou à côté d'une clé d'essai.
        ('<div class="cf-turnstile" data-sitekey="0x4AAAAAAAabcdef"></div>', False),
        (TEST_WIDGET + '<div data-sitekey="0x4AAAAAAAabcdef"></div>', False),
        # Une clé calculée ou absente ne prouve rien.
        ('<div class="cf-turnstile"></div>', False),
        (TEST_WIDGET + "<script>turnstile.render('#c', {sitekey: KEY})</script>", False),
        # Un autre défi sur la même page.
        (TEST_WIDGET + '<div class="g-recaptcha"></div>', False),
        ("<title>Just a moment...</title>" + TEST_WIDGET, False),
        ("<p>Verify you are human</p>" + TEST_WIDGET, False),
        # Un widget sans clé à côté d'un widget d'essai, ou une clé d'essai en commentaire.
        (TEST_WIDGET + '<div class="cf-turnstile" id="autre"></div>', False),
        (
            '<!-- data-sitekey="1x00000000000000000000AA" --><div class="cf-turnstile"></div>',
            False,
        ),
        # Seul le jeton factice peut être déjà posé.
        (TEST_WIDGET + '<input name="cf-turnstile-response" value="0.vrai-jeton">', False),
        (TEST_WIDGET + '<input name="cf-turnstile-response" value="XXXX.DUMMY.TOKEN.XXXX">', True),
        (TEST_WIDGET + '<input name="cf-turnstile-response" value="">', True),
        # Un autre captcha, même sans widget visible.
        (
            TEST_WIDGET + '<script src="https://www.google.com/recaptcha/api.js"></script>',
            False,
        ),
        (TEST_WIDGET + "<script>grecaptcha.execute('x')</script>", False),
    ],
)
def test_only_the_official_test_keys_are_tolerated(html, tolerated):
    assert only_test_turnstile(200, {}, html) is tolerated


def test_a_cloudflare_interstitial_is_never_a_test():
    assert not only_test_turnstile(200, {"cf-mitigated": "challenge"}, TEST_WIDGET)


async def test_a_page_outside_the_rules_is_not_sent_to_the_browser(renderers):
    renderer, browser = renderers(RULES)
    other = "https://recette.example/compte"
    assert (await renderer.capability(PAGE)).allowed
    assert (await renderer.capability(other)).reason is RenderFailure.DESTINATION_DENIED
    result = await renderer.render(fetched(other))
    assert result.failure is RenderFailure.DESTINATION_DENIED
    assert not browser.calls


async def test_a_redirect_out_of_the_designated_pages_is_dropped(renderers):
    renderer, browser = renderers(RULES, Browser(final="https://recette.example/compte"))
    result = await renderer.render(fetched())
    assert result.failure is RenderFailure.DESTINATION_DENIED
    assert not result.content and browser.calls


async def test_a_login_form_is_not_a_designated_page(renderers):
    renderer, browser = renderers(RULES)
    result = await renderer.render(fetched(html='<form><input type="password"></form>'))
    assert result.failure is RenderFailure.AUTHENTICATION_REQUIRED
    assert not browser.calls
    # Sans pages désignées, le comportement d'avant : un encart de connexion sur
    # une page publique ne bloque rien.
    renderer, browser = renderers(RenderRules())
    assert (await renderer.render(fetched(html='<input type="password">'))).ok


@pytest.mark.parametrize("where", ["direct", "rendered"])
async def test_test_widget_needs_the_instance_to_allow_it(renderers, where):
    source = TEST_WIDGET if where == "direct" else "<div></div>"
    html = TEST_WIDGET if where == "rendered" else "<p>rendu</p>"
    strict, _ = renderers(RULES, Browser(html))
    refused = await strict.render(fetched(html=source))
    assert refused.failure is RenderFailure.HUMAN_VERIFICATION
    lab, _ = renderers(RenderRules(RULES.pages, turnstile_test=True), Browser(html))
    assert (await lab.render(fetched(html=source))).ok


@pytest.mark.parametrize(
    "host", ["challenges.cloudflare.com", "js.hcaptcha.com", "www.recaptcha.net"]
)
async def test_the_browser_cannot_load_a_verification_service(renderers, host):
    """Même listé dans les domaines, hors recette : aucun défi n'est résolu."""
    real, _ = renderers(RULES)
    real.policy = HostPolicy(("recette.example", host))
    assert not real._filter_allows(host)
    assert real._filter_allows("recette.example")
    lab, _ = renderers(RenderRules(RULES.pages, turnstile_test=True))
    lab.policy = HostPolicy(("recette.example", host))
    assert lab._filter_allows(host)


class Wanderer(Browser):
    """La page renvoie ailleurs avant de revenir : seule l'adresse finale reste."""

    async def request(self, url, budget, grace=5.0, proxy="", **extra):
        for lease in self.service.proxy._leases.values():
            lease.offpage += 1
        return await super().request(url, budget, grace, proxy, **extra)


async def test_an_intermediate_navigation_outside_the_pages_voids_the_render(renderers):
    renderer, browser = renderers(RULES, Wanderer())
    result = await renderer.render(fetched())
    assert result.failure is RenderFailure.DESTINATION_DENIED
    assert not result.content and browser.calls


async def test_the_filter_refuses_an_http_navigation_outside_the_pages(monkeypatch):
    async def resolve(*args):
        return ["127.0.0.1"]

    monkeypatch.setattr(safety, "resolve_host", resolve)

    async def origin(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(origin, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    proxy = RenderProxy("127.0.0.1")
    rules = RenderRules((f"http://lab.example:{port}/p/",))
    lease = Lease(
        allows=lambda host: True,
        private_hosts=frozenset({"lab.example"}),
        ports=frozenset({port}),
        peers=frozenset({"127.0.0.1"}),
        page_ok=rules.eligible,
    )
    filter_port = await proxy.open(lease)

    async def ask(path: str, accept: str) -> bytes:
        reader, writer = await asyncio.open_connection("127.0.0.1", filter_port)
        writer.write(
            f"GET http://lab.example:{port}{path} HTTP/1.1\r\n"
            f"Host: lab.example\r\nAccept: {accept}\r\n\r\n".encode()
        )
        answer = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        return answer.split(b"\r\n")[0]

    try:
        assert b"200" in await ask("/p/fiche", "text/html,application/xhtml+xml")
        assert b"200" in await ask("/style.css", "text/css,*/*;q=0.1")
        assert lease.offpage == 0
        assert b"403" in await ask("/compte/supprimer", "text/html,*/*")
        assert lease.offpage == 1
    finally:
        await proxy.close()
        server.close()
        await server.wait_closed()


async def test_flaresolverr_receives_no_session_and_no_cookie(monkeypatch):
    sent: list[dict] = []
    solver = FlareSolverr("http://solver.example:8191/v1", timeout_ms=20000)

    async def command(payload, limit):
        sent.append(payload)
        return 200, {"status": "error", "message": "essai"}

    monkeypatch.setattr(solver, "command", command)
    try:
        await solver.request(PAGE, 20000, proxy="http://127.0.0.1:1", wait=2)
    finally:
        await solver.close()
    assert set(sent[0]) == {"cmd", "url", "maxTimeout", "disableMedia", "proxy", "waitInSeconds"}


async def test_a_real_widget_stays_refused_in_the_lab(renderers):
    real = '<div class="cf-turnstile" data-sitekey="0x4AAAAAAAabcdef"></div>'
    rules = RenderRules(RULES.pages, turnstile_test=True)
    renderer, browser = renderers(rules)
    result = await renderer.render(fetched(html=real))
    assert result.failure is RenderFailure.HUMAN_VERIFICATION
    assert not browser.calls
    renderer, _ = renderers(rules, Browser(real))
    assert (await renderer.render(fetched())).failure is RenderFailure.HUMAN_VERIFICATION


async def test_the_wait_is_given_to_the_browser(renderers):
    renderer, browser = renderers(RenderRules(RULES.pages, wait_seconds=3))
    assert (await renderer.render(fetched())).ok
    assert browser.calls[0][2] == {"wait": 3}
    renderer, browser = renderers(RULES)
    await renderer.render(fetched())
    assert browser.calls[0][2] == {}


def instance(**extra) -> dict:
    return {
        "id": "recette",
        "type": "json_catalog",
        "enabled": True,
        "domains": ["recette.example"],
        "config": {"path": "/config/x.json"},
        **extra,
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"render_pages": ["https://recette.example/a?b=1"]},
        {"render_pages": ["https://recette.example"]},
        {"render_pages": ["https://u:p@recette.example/a"]},
        {"render_pages": ["ftp://recette.example/a"]},
        {"render_pages": ["http://recette.example/a"]},  # public : https
        {"render_pages": ["HTTP://recette.example/a"]},
        {"render_pages": ["https://autre.example/a"]},  # hors des domaines
        {"render_turnstile_test": True, "allow_render": True},
        {"render_turnstile_test": True, "render_pages": ["https://recette.example/a"]},
        {  # hôte public : ce n'est pas une recette
            "render_turnstile_test": True,
            "allow_render": True,
            "render_pages": ["https://recette.example/a"],
        },
        {"render_wait_seconds": 11},
    ],
)
def test_refused_policy(tmp_path, extra):
    registry = ProviderRegistry(DomainLimiter())
    registry.load(tmp_path, [instance(**extra)])
    assert "recette" in registry.errors and "recette" not in registry.instances


def test_the_policy_changes_the_cache_but_not_the_releases(tmp_path):
    def loaded(**extra):
        registry = ProviderRegistry(DomainLimiter())
        # Recette : les clés d'essai ne sont permises que sur private_hosts.
        registry.load(tmp_path, [instance(private_hosts=["recette.example"], **extra)])
        assert not registry.errors
        return registry.instances["recette"]

    plain = loaded()
    empty = loaded(render_pages=[], render_wait_seconds=0, render_turnstile_test=False)
    strict = loaded(
        allow_render=True,
        render_pages=["https://recette.example/a"],
        render_wait_seconds=2,
        render_turnstile_test=True,
    )
    assert empty.fingerprint == plain.fingerprint
    assert strict.fingerprint != loaded(allow_render=True).fingerprint
    assert strict.source_fingerprint == loaded(allow_render=True).source_fingerprint
    assert plain.source_fingerprint in strict.source_variants
