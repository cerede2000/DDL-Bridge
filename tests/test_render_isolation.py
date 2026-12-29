"""Défauts relevés par la revue de sécurité du rendu filtré.

Chaque essai passe par le vrai filtre, sur des connexions locales ; seul
FlareSolverr est remplacé par ce que son navigateur ferait.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import httpx
import pytest

from conftest import start_server
from ddl_bridge.net import safety
from ddl_bridge.net.http import DomainLimiter, Fetched, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.resolve import render_proxy
from ddl_bridge.resolve.render_proxy import CHECK_HOST, Lease
from ddl_bridge.resolve.renderer import Outcome, RenderService, Verdict
from ddl_bridge.sdk import RenderFailure


class Browser:
    """Tient la place de FlareSolverr : ``during`` joue le navigateur."""

    host, port, timeout_ms, concurrency = "127.0.0.1", 1, 3000, 1

    def __init__(self, during: Callable[[str], Awaitable[Outcome | None]]) -> None:
        self.during = during
        self.proxies: list[str] = []

    async def request(self, url, budget, grace=5.0, proxy=""):
        self.proxies.append(proxy)
        return await self.during(proxy) or Outcome(Verdict.OK, url=url, html="<p>ok</p>")

    async def close(self) -> None:
        pass


def service_with(during) -> RenderService:
    return RenderService(Browser(during), proxy_host="127.0.0.1", limiter=DomainLimiter())


def allow(host: str) -> Lease:
    return Lease(
        allows=lambda name: name == host,
        private_hosts=frozenset({"127.0.0.1"}),
        check_page=b"ok",
        ports=frozenset(range(1, 65536)),
    )


async def send(proxy: str, request: bytes, source: str = "127.0.0.1") -> bytes:
    """La réponse du filtre, ou rien s'il a fermé ou n'écoute plus."""
    target = urlsplit(proxy)
    try:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", target.port, local_addr=(source, 0)
        )
    except OSError:
        return b""
    try:
        writer.write(request)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), 5)
    except (OSError, TimeoutError):
        return b""
    finally:
        writer.close()


def get(url: str) -> bytes:
    return f"GET {url} HTTP/1.1\r\nHost: x\r\n\r\n".encode()


CHECK = get(f"http://{CHECK_HOST}/")


async def render_once(service: RenderService, lease: Lease) -> Outcome:
    lane = await service.take_lane(5)
    return await service.through_filter(lane, lease, "http://site.test/", 3000, 1.0)


async def test_a_browser_left_behind_gets_nothing_from_the_next_render():
    """FlareSolverr peut garder un navigateur après la réponse attendue : il ne
    doit pas hériter des droits de l'instance suivante."""
    replies: list[bytes] = []

    async def during(proxy):
        if len(browser.proxies) == 2:  # le premier navigateur vit encore
            replies.append(await send(browser.proxies[0], CHECK))
            replies.append(await send(browser.proxies[1], CHECK))

    service = service_with(during)
    browser = service.backend
    try:
        await render_once(service, allow("a.test"))
        second = allow("b.test")
        await render_once(service, second)
    finally:
        await service.close()
    old, new = replies
    assert b" 200 " not in old.split(b"\r\n")[0]
    assert b" 200 " in new.split(b"\r\n")[0]


async def test_strangers_cannot_take_the_connections_of_a_render():
    replies: list[bytes] = []

    async def during(proxy):
        port = urlsplit(proxy).port
        idle = [
            await asyncio.open_connection("127.0.0.1", port, local_addr=("127.0.0.2", 0))
            for _ in range(render_proxy.MAX_CONNECTIONS + 8)
        ]
        await asyncio.sleep(0.1)
        replies.append(await send(proxy, CHECK))
        for _, writer in idle:
            writer.close()

    service = service_with(during)
    try:
        await render_once(service, allow("a.test"))
    finally:
        await service.close()
    assert replies[0].startswith(b"HTTP/1.1 200 ")


async def test_nothing_is_opened_once_the_render_is_over(monkeypatch):
    received: list[bytes] = []
    resolving, resume = asyncio.Event(), asyncio.Event()

    async def serve(reader, writer):
        received.append(await reader.read(1024))
        writer.close()

    site = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = site.sockets[0].getsockname()[1]
    original = safety.resolve_host

    async def resolve(host, number):
        if host != "lent.test":
            return await original(host, number)
        resolving.set()
        await resume.wait()
        return ["127.0.0.1"]

    monkeypatch.setattr(safety, "resolve_host", resolve)
    pending: list[asyncio.Task] = []

    async def during(proxy):
        pending.append(asyncio.create_task(send(proxy, get(f"http://lent.test:{port}/"))))
        await resolving.wait()

    service = service_with(during)
    try:
        lease = allow("lent.test")
        lease.private_hosts = frozenset({"lent.test"})
        await render_once(service, lease)
        resume.set()
        await asyncio.gather(*pending)
        await asyncio.sleep(0.1)
    finally:
        await service.close()
        site.close()
    assert received == []


async def test_past_its_byte_budget_a_render_gets_no_new_connection(monkeypatch):
    monkeypatch.setattr(render_proxy, "MAX_LEASE_BYTES", 64)
    replies: list[bytes] = []

    async def during(proxy):
        lease_filler = get(f"http://{CHECK_HOST}/" + "x" * 100)
        await send(proxy, lease_filler)
        replies.append(await send(proxy, CHECK))

    service = service_with(during)
    try:
        await render_once(service, allow("a.test"))
    finally:
        await service.close()
    assert replies[0].startswith(b"HTTP/1.1 403 ")


async def test_shutdown_does_not_wait_for_a_render():
    started = asyncio.Event()

    async def during(proxy):
        started.set()
        await asyncio.sleep(30)

    service = service_with(during)
    render = asyncio.create_task(render_once(service, allow("a.test")))
    await started.wait()
    await asyncio.wait_for(service.close(), 2)
    outcome = await asyncio.wait_for(render, 2)
    assert outcome.verdict is Verdict.UNAVAILABLE


def scoped(service: RenderService, *domains: str, private=("127.0.0.1",)):
    return service.scoped("essai", HostPolicy(domains, frozenset(private)), True)


def page(url: str) -> Fetched:
    headers = httpx.Headers({"Content-Type": "text/html"})
    return Fetched(200, url, headers, b"<noscript>JavaScript</noscript>", anonymous_get=True)


async def test_a_final_address_the_filter_never_saw_is_discarded():
    """Chromium ne passe par aucun proxy vers la boucle locale : une page qui y
    renvoie rapporterait le contenu de la machine de FlareSolverr."""

    async def during(proxy):
        await send(proxy, get("http://127.0.0.1/page"))
        return Outcome(Verdict.OK, url="http://localhost/interne", html="<p>interne</p>")

    service = service_with(during)
    try:
        renderer = scoped(service, private=("127.0.0.1", "localhost"))
        result = await renderer.render(page("http://127.0.0.1/page"))
    finally:
        await service.close()
    assert result.failure is RenderFailure.UNSAFE_EGRESS
    assert result.content == b""


@pytest.mark.parametrize("loaded", [True, False])
async def test_a_page_that_hangs_does_not_suspend_the_service(loaded):
    """La page demandée au filtre prouve que le service marche : son silence
    n'est alors que celui de la page."""

    async def during(proxy):
        if loaded:
            await send(proxy, get("http://127.0.0.1/page"))
        return Outcome(Verdict.TIMEOUT, "service_sans_reponse")

    service = service_with(during)
    try:
        renderer = scoped(service)
        for _ in range(4):
            result = await renderer.render(page("http://127.0.0.1/page"))
    finally:
        await service.close()
    assert result.failure is (RenderFailure.TIMEOUT if loaded else RenderFailure.UNAVAILABLE)
    assert service.breaker.state("flaresolverr")["state"] == ("closed" if loaded else "open")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/p?ticket=abc",
        "http://127.0.0.1/p?sig=abc",
        "http://127.0.0.1/p?PHPSESSID=abc",
        "http://127.0.0.1/p;jsessionid=ABC",
    ],
)
async def test_an_address_carrying_a_secret_stays_in_the_bridge(url):
    service = service_with(lambda proxy: None)
    try:
        assert not scoped(service).allows(url)
    finally:
        await service.close()


async def test_a_hostile_name_is_a_refusal_not_an_error():
    service = service_with(lambda proxy: None)
    try:
        renderer = scoped(service, "example.test")
        allowed = await renderer.capability(f"http://{'a' * 70}.example.test/")
    finally:
        await service.close()
    assert not allowed.allowed


async def test_a_redirect_reached_with_credentials_is_not_anonymous():
    from http.server import BaseHTTPRequestHandler

    class Site(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/start":
                self.send_response(302)
                port = self.server.server_address[1]
                self.send_header("Location", f"http://localhost:{port}/page?x=1")
            else:
                self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server, url = start_server(Site)
    http = SafeHttp(HostPolicy(None, frozenset({"127.0.0.1", "localhost"})), DomainLimiter())
    try:
        direct = await http.get(f"{url}/start")
        with_secret = await http.get(f"{url}/start", headers={"Authorization": "Bearer x"})
    finally:
        await http.close()
        server.shutdown()
        server.server_close()
    assert direct.anonymous_get
    assert not with_secret.anonymous_get
