"""Le filtre imposé au navigateur, sur de vraies connexions locales."""

from __future__ import annotations

import asyncio

import pytest

from ddl_bridge.net import safety
from ddl_bridge.resolve.render_proxy import CHECK_HOST, Lease, RenderProxy


class Upstream:
    """Un site local : note les requêtes reçues et répond une page."""

    def __init__(self) -> None:
        self.received: list[bytes] = []

    async def __aenter__(self) -> Upstream:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc) -> None:
        self.server.close()

    async def _serve(self, reader, writer) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        self.received.append(head)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\npage")
        await writer.drain()
        writer.close()


@pytest.fixture
async def proxy():
    service = RenderProxy("127.0.0.1")
    yield service
    await service.close()


def lease(upstream: Upstream | None = None, **changes) -> Lease:
    values = {
        "allows": lambda host: host in ("127.0.0.1", "intranet.test", "site.test"),
        "private_hosts": frozenset({"127.0.0.1"}),
        "peers": frozenset({"127.0.0.1"}),
        "ports": frozenset({80, 443, upstream.port if upstream else 80}),
    }
    values.update(changes)
    return Lease(**values)


async def ask(port: int, request: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(request)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), 5)
    finally:
        writer.close()


def get(url: str, *headers: str) -> bytes:
    lines = [f"GET {url} HTTP/1.1", "Host: x", *headers]
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def status(reply: bytes) -> int:
    return int(reply.split(b" ", 2)[1]) if reply else 0


async def test_an_allowed_page_passes_and_is_recorded(proxy):
    async with Upstream() as upstream:
        current = lease(upstream)
        port = await proxy.open(current)
        url = f"http://127.0.0.1:{upstream.port}/page?q=1"
        reply = await ask(port, get(url, "Proxy-Connection: keep-alive"))
        assert status(reply) == 200 and reply.endswith(b"page")
        assert current.seen == {"127.0.0.1"} and not current.denied
        [sent] = upstream.received
        assert sent.startswith(b"GET /page?q=1 HTTP/1.1\r\n")
        assert b"proxy-connection" not in sent.lower()


async def test_nothing_listens_after_a_render(proxy):
    current = lease()
    port = await proxy.open(current)
    proxy.release(current)
    await asyncio.sleep(0)
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)


async def test_only_flaresolverr_may_use_the_filter(proxy):
    async with Upstream() as upstream:
        port = await proxy.open(lease(upstream, peers=frozenset({"10.9.8.7"})))
        url = f"http://127.0.0.1:{upstream.port}/"
        assert status(await ask(port, get(url))) == 403
        assert proxy.refused_peer == "127.0.0.1" and upstream.received == []


@pytest.mark.parametrize(
    "target",
    [
        "http://autre.test/",  # hors des domaines de l'instance
        "http://127.0.0.1:22/",  # port non prévu pour un hôte public
        "http://intranet.test/",  # domaine permis, adresse interne non déclarée
        "http://user@127.0.0.1/",
        "ftp://127.0.0.1/",
    ],
)
async def test_refused_requests(proxy, monkeypatch, target):
    async def resolve(host, port):
        return ["10.0.0.5"] if host == "intranet.test" else ["127.0.0.1"]

    monkeypatch.setattr(safety, "resolve_host", resolve)
    port = await proxy.open(lease(private_hosts=frozenset()))
    assert status(await ask(port, get(target))) == 403


async def test_a_name_that_rebinds_to_the_inside_is_refused(proxy, monkeypatch):
    """La résolution est celle de la connexion : une seconde réponse DNS vers
    l'intérieur est refusée comme la première."""
    answers = iter([["127.0.0.1"], ["169.254.169.254"]])

    async def resolve(host, port):
        return next(answers)

    async with Upstream() as upstream:
        monkeypatch.setattr(safety, "resolve_host", resolve)
        current = lease(upstream, private_hosts=frozenset({"site.test"}))
        port = await proxy.open(current)
        url = f"http://site.test:{upstream.port}/"
        assert status(await ask(port, get(url))) == 200
        current.private_hosts = frozenset()
        assert status(await ask(port, get(url))) == 403
        assert len(upstream.received) == 1


async def test_a_second_request_on_the_same_connection_is_not_forwarded(proxy):
    async with Upstream() as upstream:
        port = await proxy.open(lease(upstream))
        url = f"http://127.0.0.1:{upstream.port}/"
        await ask(port, get(url) + get("http://autre.test/secret"))
        assert len(upstream.received) == 1


async def test_chunked_bodies_are_refused(proxy):
    async with Upstream() as upstream:
        port = await proxy.open(lease(upstream))
        url = f"http://127.0.0.1:{upstream.port}/"
        reply = await ask(port, get(url, "Transfer-Encoding: chunked"))
        assert status(reply) == 403 and upstream.received == []


async def test_a_tunnel_reaches_only_an_allowed_host(proxy):
    async with Upstream() as upstream:
        current = lease(upstream)
        port = await proxy.open(current)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(f"CONNECT 127.0.0.1:{upstream.port} HTTP/1.1\r\n\r\n".encode())
        assert b" 200 " in await reader.readuntil(b"\r\n\r\n")
        writer.write(b"GET /tls HTTP/1.1\r\n\r\n")
        assert (await asyncio.wait_for(reader.read(), 5)).endswith(b"page")
        writer.close()
        refused = await ask(port, b"CONNECT autre.test:443 HTTP/1.1\r\n\r\n")
        assert status(refused) == 403 and current.denied["autre.test"] == 1


async def test_the_end_of_a_render_closes_its_connections(proxy):
    async with Upstream() as upstream:
        current = lease(upstream)
        port = await proxy.open(current)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(f"CONNECT 127.0.0.1:{upstream.port} HTTP/1.1\r\n\r\n".encode())
        await reader.readuntil(b"\r\n\r\n")
        proxy.release(current)
        assert await asyncio.wait_for(reader.read(), 5) == b""
        writer.close()


async def test_the_check_page_is_served_by_the_filter_itself(proxy):
    current = lease(check_page=b"<div>ok</div>", allows=lambda host: False)
    port = await proxy.open(current)
    reply = await ask(port, get(f"http://{CHECK_HOST}/"))
    assert status(reply) == 200 and reply.endswith(b"<div>ok</div>")
    assert current.seen == {CHECK_HOST}
