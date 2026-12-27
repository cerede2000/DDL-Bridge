"""Proxy de sortie du navigateur : domaines, adresses, ports et CAPTCHA."""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

import httpx
import pytest

from ddl_bridge.net.egress import EgressProxy
from ddl_bridge.net.safety import HostPolicy


@pytest.fixture
async def proxy(media):
    port = urlsplit(media).port
    policy = HostPolicy(("public.example",), frozenset({"127.0.0.1"}))
    server = await EgressProxy(policy, frozenset({port})).serve("127.0.0.1", 0)
    yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    server.close()


async def fetch(proxy: str, url: str) -> httpx.Response:
    async with httpx.AsyncClient(proxy=proxy, trust_env=False, timeout=5) as client:
        return await client.get(url)


async def raw(proxy: str, request: str) -> bytes:
    parts = urlsplit(proxy)
    reader, writer = await asyncio.open_connection(parts.hostname, parts.port)
    writer.write(request.encode())
    await writer.drain()
    reply = await asyncio.wait_for(reader.read(4096), 5)
    writer.close()
    return reply


async def test_declared_host_passes(proxy, media):
    response = await fetch(proxy, f"{media}/health?x=1")
    assert response.status_code == 200
    assert response.text == "ok"


async def test_connect_tunnel(proxy, media):
    target = urlsplit(media).netloc
    parts = urlsplit(proxy)
    reader, writer = await asyncio.open_connection(parts.hostname, parts.port)
    writer.write(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
    assert b"200" in await reader.readuntil(b"\r\n\r\n")
    writer.write(f"GET /health HTTP/1.1\r\nHost: {target}\r\nConnection: close\r\n\r\n".encode())
    assert (await asyncio.wait_for(reader.read(), 5)).endswith(b"ok")
    writer.close()


@pytest.mark.parametrize(
    "request_line",
    [
        "CONNECT other.example:443 HTTP/1.1",
        "CONNECT localhost:{port} HTTP/1.1",
        "CONNECT 127.0.0.1:22 HTTP/1.1",
        "CONNECT 169.254.169.254:{port} HTTP/1.1",
        "CONNECT challenges.cloudflare.com:{port} HTTP/1.1",
        "GET http://10.0.0.1:{port}/ HTTP/1.1",
        "GET ftp://public.example/ HTTP/1.1",
    ],
)
async def test_refused(proxy, media, request_line):
    line = request_line.format(port=urlsplit(media).port)
    assert (await raw(proxy, f"{line}\r\n\r\n")).startswith(b"HTTP/1.1 403")


async def test_garbage_is_rejected(proxy):
    assert (await raw(proxy, "n'importe quoi\r\n\r\n")).startswith(b"HTTP/1.1 ")
