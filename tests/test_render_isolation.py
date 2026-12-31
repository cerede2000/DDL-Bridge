"""Isolation du rendu : le bridge ne parle qu'à turnsolver.

Il n'ouvre aucun port pour son navigateur, n'a aucune connexion avec lui et
recontrôle tout ce que le service rapporte. Le double tient la place du client
turnsolver.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import httpx
import pytest

from conftest import start_server
from ddl_bridge.net.http import DomainLimiter, Fetched, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.resolve.renderer import RenderService
from ddl_bridge.resolve.solver_client import TurnsolverClient
from ddl_bridge.sdk import RenderFailure, SolverError, TurnsolverResponse


class Solver:
    """Tient la place du client turnsolver : ``during`` joue le service."""

    host, port, timeout_ms, concurrency = "solver.example", 8191, 3000, 1

    def __init__(self, during: Callable[[], Awaitable[TurnsolverResponse | None]]) -> None:
        self.during = during

    async def request_get(self, url, **options):
        answer = await self.during()
        return answer or TurnsolverResponse(
            url=url, status=200, html="<p>ok</p>", challenge_solved=True
        )

    async def close(self) -> None:
        pass


async def nothing() -> None:
    return None


def service_with(during=nothing) -> RenderService:
    return RenderService(Solver(during), limiter=DomainLimiter())


def scoped(service: RenderService, *domains: str, private=("127.0.0.1",)):
    return service.scoped("essai", HostPolicy(domains, frozenset(private)), True)


def page(url: str) -> Fetched:
    headers = httpx.Headers({"Content-Type": "text/html"})
    return Fetched(200, url, headers, b"<noscript>JavaScript</noscript>", anonymous_get=True)


async def test_the_bridge_only_talks_to_turnsolver(monkeypatch):
    """Ni port d'écoute pour le navigateur, ni requête du rendu vers la source :
    seul le service est appelé, sur sa propre adresse."""
    asked: list[tuple[str, str]] = []

    def answering(name: str, payload: bytes):
        from http.server import BaseHTTPRequestHandler

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                asked.append((name, self.path))
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST

        return Handler

    async def no_server(*args, **kwargs):
        raise AssertionError("le rendu n'ouvre aucun port")

    site, site_url = start_server(answering("source", b""))
    answer = (
        b'{"status":"ok","message":"Challenge solved!",'
        b'"solution":{"url":"%s/page","status":200,"response":"<p>ok</p>"}}'
    ) % site_url.encode()
    api, api_url = start_server(answering("turnsolver", answer))
    monkeypatch.setattr(asyncio, "start_server", no_server)
    service = RenderService(TurnsolverClient(api_url), limiter=DomainLimiter())
    try:
        result = await scoped(service).render(page(f"{site_url}/page"))
    finally:
        await service.close()
        for server in (site, api):
            server.shutdown()
            server.server_close()
    assert result.ok and result.text() == "<p>ok</p>"
    assert asked == [("turnsolver", "/v1")]


async def test_shutdown_does_not_wait_for_a_render():
    started = asyncio.Event()

    async def during():
        started.set()
        await asyncio.sleep(30)

    service = service_with(during)
    render = asyncio.create_task(scoped(service).render(page("http://127.0.0.1/page")))
    await started.wait()
    await asyncio.wait_for(service.close(), 2)
    result = await asyncio.wait_for(render, 2)
    assert result.failure is RenderFailure.UNAVAILABLE


async def test_an_undeclared_internal_final_address_is_discarded():
    """turnsolver ne filtre pas son réseau : le bridge recontrôle l'adresse finale."""

    async def during():
        return TurnsolverResponse(
            url="http://localhost/interne",
            status=200,
            html="<p>interne</p>",
            challenge_solved=True,
        )

    service = service_with(during)
    try:
        renderer = scoped(service, "localhost")
        result = await renderer.render(page("http://127.0.0.1/page"))
    finally:
        await service.close()
    assert result.failure is RenderFailure.DESTINATION_DENIED
    assert result.content == b""


@pytest.mark.parametrize(
    ("reason", "failure", "circuit"),
    [
        ("delai_du_navigateur", RenderFailure.TIMEOUT, "closed"),  # la page
        ("service_sans_reponse", RenderFailure.TIMEOUT, "open"),  # le service
    ],
)
async def test_a_page_that_hangs_does_not_suspend_the_service(reason, failure, circuit):
    async def during():
        raise SolverError(reason)

    service = service_with(during)
    try:
        renderer = scoped(service)
        for _ in range(3):
            result = await renderer.render(page("http://127.0.0.1/page"))
    finally:
        await service.close()
    assert result.failure is failure
    assert service.breaker.state("solver")["state"] == circuit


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
    service = service_with()
    try:
        assert not scoped(service).allows(url)
    finally:
        await service.close()


async def test_a_hostile_name_is_a_refusal_not_an_error():
    service = service_with()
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
