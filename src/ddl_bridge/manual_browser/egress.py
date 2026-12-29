"""HTTPS-only proxy for the human browser. Separate from automatic rendering.

Bearer capability is limited to exact public hosts, a session and its expiry.
No HTTP plaintext, IP literals, private exceptions, or open proxy.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

from ddl_bridge.manual_browser.protocol import verify_grant
from ddl_bridge.net.safety import BlockedDestination, HostPolicy, resolve_host

MAX_HEADER = 16_384
MAX_TUNNEL_BYTES = 16 * 1024 * 1024
MAX_SESSION_BYTES = 64 * 1024 * 1024
MAX_CONNECTIONS = 64


def secret(name: str) -> str:
    value = os.getenv(name, "")
    if not value and (path := os.getenv(name + "_FILE")):
        value = Path(path).read_text(encoding="utf-8").strip()
    if len(value) < 32:
        raise RuntimeError(f"{name} must be at least 32 characters")
    return value


class ManualEgress:
    def __init__(self, key: str):
        self.key = key
        self.limit = asyncio.Semaphore(MAX_CONNECTIONS)
        self.usage: dict[str, tuple[int, int]] = {}

    def authorize(self, head: bytes) -> tuple[str, str, int]:
        lines = head.decode("ascii").split("\r\n")
        method, target, version = lines[0].split(" ")
        if method != "CONNECT" or version not in ("HTTP/1.1", "HTTP/1.0"):
            raise ValueError("connect_only")
        p = urlsplit("//" + target)
        host = p.hostname or ""
        if p.port != 443 or p.username or p.password or p.path or p.query or p.fragment:
            raise ValueError("bad_target")
        auth = [
            line.partition(":")[2].strip()
            for line in lines[1:]
            if line.lower().startswith("proxy-authorization:")
        ]
        if len(auth) != 1 or not auth[0].startswith("Basic "):
            raise PermissionError("authentication_required")
        ident, token = base64.b64decode(auth[0][6:], validate=True).decode("ascii").split(":", 1)
        exp = verify_grant(self.key, token, ident, host)
        return ident, host, exp

    def count(self, ident: str, exp: int, n: int) -> None:
        now = time.time()
        self.usage = {k: v for k, v in self.usage.items() if v[0] > now}
        previous = self.usage.get(ident, (exp, 0))[1]
        if len(self.usage) >= 128 and ident not in self.usage:
            raise ValueError("capacity")
        if previous + n > MAX_SESSION_BYTES:
            raise ValueError("budget")
        self.usage[ident] = (exp, previous + n)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.limit.locked():
            writer.close()
            return
        async with self.limit:
            await self._handle(reader, writer)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        remote_writer = None
        established = False
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            ident, host, exp = self.authorize(head)
            self.count(ident, exp, 0)
            ips = await asyncio.wait_for(resolve_host(host, 443), 5)
            # All DNS answers must be public, connection is pinned to checked IP.
            checked = HostPolicy((host,)).check_ips(host, ips)
            remote_reader, remote_writer = await asyncio.wait_for(
                asyncio.open_connection(checked[0], 443), 5
            )
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            established = True

            total = 0

            async def pipe(source, sink):
                nonlocal total
                while time.time() < exp:
                    chunk = await asyncio.wait_for(source.read(32768), 30)
                    if not chunk:
                        return
                    total += len(chunk)
                    if total > MAX_TUNNEL_BYTES:
                        return
                    self.count(ident, exp, len(chunk))
                    sink.write(chunk)
                    await asyncio.wait_for(sink.drain(), 5)

            tasks = [
                asyncio.create_task(pipe(reader, remote_writer)),
                asyncio.create_task(pipe(remote_reader, writer)),
            ]
            try:
                await asyncio.wait(
                    tasks, timeout=max(0, exp - time.time()), return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except PermissionError:
            writer.write(
                b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                b'Proxy-Authenticate: Basic realm="manual"\r\n'
                b"Content-Length: 0\r\nConnection: close\r\n\r\n"
            )
        except (
            ValueError,
            KeyError,
            TypeError,
            binascii.Error,
            OSError,
            TimeoutError,
            BlockedDestination,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            if not established:
                writer.write(
                    b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
        finally:
            for stream in (writer, remote_writer):
                if stream:
                    stream.close()


async def serve() -> None:
    service = ManualEgress(secret("MANUAL_EGRESS_KEY"))
    server = await asyncio.start_server(service.handle, "0.0.0.0", 3129, limit=MAX_HEADER)  # noqa: S104
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve())
