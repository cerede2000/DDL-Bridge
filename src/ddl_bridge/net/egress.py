"""Proxy de sortie du navigateur optionnel.

FlareSolverr est placé sur un réseau sans accès extérieur : sa seule issue est
ce proxy, qui applique à la page et à ses sous-ressources la liste des domaines
autorisés et le contrôle des adresses. Il refuse toujours les services de
CAPTCHA, pour qu'aucune vérification humaine ne puisse être résolue.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from urllib.parse import urlsplit

from ddl_bridge.net.safety import BlockedDestination, HostPolicy, host_matches, resolve_host

log = logging.getLogger("ddl_bridge.egress")

CAPTCHA_DOMAINS = (
    "challenges.cloudflare.com",
    "recaptcha.net",
    "hcaptcha.com",
    "google.com",
)
MAX_HEADER_BYTES = 16 * 1024
HEADER_TIMEOUT = 10.0
IDLE_TIMEOUT = 30.0
_DROPPED = frozenset({"proxy-connection", "proxy-authorization", "connection", "keep-alive"})


@dataclass(frozen=True)
class EgressProxy:
    policy: HostPolicy
    ports: frozenset[int] = frozenset({80, 443})

    async def serve(self, host: str, port: int) -> asyncio.Server:
        limit = asyncio.Semaphore(64)

        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            async with limit:
                await self._handle(reader, writer)

        return await asyncio.start_server(handle, host, port, limit=MAX_HEADER_BYTES)

    async def _open(self, host: str, port: int):
        if any(host_matches(host, domain) for domain in CAPTCHA_DOMAINS):
            raise BlockedDestination("domaine toujours refusé (CAPTCHA, Google)")
        if port not in self.ports:
            raise BlockedDestination("port non autorisé")
        url_host = f"[{host}]" if ":" in host else host
        self.policy.check_url(f"http://{url_host}:{port}/")
        addresses = self.policy.check_ips(host, await resolve_host(host, port))
        return await asyncio.wait_for(asyncio.open_connection(addresses[0], port), HEADER_TIMEOUT)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream: asyncio.StreamWriter | None = None
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEADER_TIMEOUT)
            lines = head.decode("latin-1").split("\r\n")
            method, target, version = lines[0].split(" ", 2)
            if method == "CONNECT":
                parts = urlsplit(f"//{target}")
                remote, upstream = await self._open(parts.hostname or "", parts.port or 443)
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                parts = urlsplit(target)
                if parts.scheme != "http":
                    raise BlockedDestination("requête non prise en charge")
                remote, upstream = await self._open(parts.hostname or "", parts.port or 80)
                path = parts.path or "/"
                if parts.query:
                    path += f"?{parts.query}"
                headers = [
                    line
                    for line in lines[1:]
                    if line and line.split(":", 1)[0].strip().lower() not in _DROPPED
                ]
                request = [f"{method} {path} {version}", *headers, "Connection: close", "", ""]
                upstream.write("\r\n".join(request).encode("latin-1"))
            await writer.drain()
            await asyncio.gather(_pipe(reader, upstream), _pipe(remote, writer))
        except BlockedDestination as exc:
            log.info("sortie refusée : %s", exc)
            _refuse(writer, "403 Forbidden")
        except (
            OSError,
            TimeoutError,
            ValueError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            _refuse(writer, "502 Bad Gateway")
        finally:
            for stream in (upstream, writer):
                if stream is not None:
                    stream.close()


def _refuse(writer: asyncio.StreamWriter, status: str) -> None:
    if not writer.is_closing():
        writer.write(
            f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
        )


async def _pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
    try:
        while data := await asyncio.wait_for(source.read(65536), IDLE_TIMEOUT):
            sink.write(data)
            await sink.drain()
    except (OSError, TimeoutError):
        pass
    finally:
        sink.close()
