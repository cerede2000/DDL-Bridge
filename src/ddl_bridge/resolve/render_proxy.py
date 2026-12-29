"""Filtre imposé au navigateur de FlareSolverr, rendu par rendu.

FlareSolverr accepte un proxy par demande : le bridge lui impose le sien. Chaque
rendu a son port neuf, fermé avec lui : un navigateur resté en vie n'hérite pas
des droits du rendu suivant. Le filtre n'accepte que les hôtes de l'instance qui
l'a demandé, résout lui-même les noms et se connecte à l'adresse vérifiée (pas
de rebinding possible). Le rendu n'est retenu que si le filtre a vu passer la
demande de la page : sinon le navigateur a pris un autre chemin.

Ce que Chromium n'envoie jamais à un proxy (boucle locale, adresses 169.254,
WebRTC en UDP) n'est pas filtré ici : voir docs/FLARESOLVERR.md.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ddl_bridge.net import safety
from ddl_bridge.net.safety import BlockedDestination, HostPolicy

log = logging.getLogger("ddl_bridge.renderer")

# Un nom que le DNS ne résout jamais : seule la voie peut y répondre, ce qui
# prouve que le navigateur passe par elle.
CHECK_HOST = "ddl-render-check.invalid"
MAX_HEADER = 32 * 1024
MAX_BODY = 1024 * 1024
MAX_LEASE_BYTES = 32 * 1024 * 1024
MAX_CONNECTIONS = 64  # par rendu
IDLE_SECONDS = 30
RECENT_PORTS = 256  # pas rouverts de sitôt


@dataclass
class Lease:
    """Ce qu'un rendu a le droit de joindre, et ce qu'il a demandé."""

    allows: Callable[[str], bool]
    private_hosts: frozenset[str] = frozenset()
    ports: frozenset[int] = frozenset({80, 443})
    peers: frozenset[str] = frozenset()  # adresses d'où FlareSolverr se présente
    check_page: bytes | None = None
    refused_port: tuple[str, int] | None = None  # FlareSolverr lui-même
    # Pages désignées : en HTTP clair, une navigation hors d'elles est refusée.
    # En HTTPS, le filtre ne voit que l'hôte.
    page_ok: Callable[[str], bool] | None = None
    offpage: int = 0
    seen: set[str] = field(default_factory=set)
    denied: Counter = field(default_factory=Counter)
    transferred: int = 0
    writers: set = field(default_factory=set)
    connections: int = 0
    port: int = 0  # posé par le filtre
    closed: bool = False
    server: asyncio.Server | None = None


class RenderProxy:
    def __init__(self, host: str) -> None:
        self.host = host  # vide : l'adresse du bridge vers FlareSolverr
        self.address = ""  # dernière adresse donnée, pour le diagnostic
        self.refused_peer = ""  # dernière origine écartée, pour le diagnostic
        self._leases: dict[int, Lease] = {}  # port → rendu en cours
        self._recent: deque[int] = deque(maxlen=RECENT_PORTS)

    async def open(self, lease: Lease) -> int:
        """Un port neuf pour ce rendu. Lève ``OSError`` s'il n'y en a pas."""
        passed: list[asyncio.Server] = []
        try:
            while True:
                server = await asyncio.start_server(
                    self._listener(lease),
                    "0.0.0.0",  # noqa: S104 - jamais publié hors du réseau Docker
                    0,
                    limit=MAX_HEADER,
                )
                port = server.sockets[0].getsockname()[1]
                if port not in self._recent:
                    break
                passed.append(server)
        finally:
            for other in passed:
                other.close()
        lease.server, lease.port = server, port
        self._recent.append(port)
        self._leases[port] = lease
        return port

    def _listener(self, lease: Lease):
        async def listener(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await self._handle(lease, reader, writer)

        return listener

    def url(self, host: str, port: int) -> str:
        self.address = f"http://{f'[{host}]' if ':' in host else host}:{port}"
        return self.address

    def release(self, lease: Lease) -> None:
        lease.closed = True
        self._leases.pop(lease.port, None)
        if lease.server is not None:
            lease.server.close()
        for writer in list(lease.writers):
            writer.close()

    async def close(self) -> None:
        for lease in list(self._leases.values()):
            self.release(lease)

    # -- une connexion du navigateur ----------------------------------------

    async def _handle(
        self, lease: Lease, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        remote: asyncio.StreamWriter | None = None
        counted = False
        try:
            peer = str((writer.get_extra_info("peername") or ("",))[0])
            peer = peer.removeprefix("::ffff:")
            if peer not in lease.peers:
                # Écarté sans rien prendre au rendu, ni place ni octets.
                self.refused_peer = peer
                log.warning("filtre de rendu : connexion refusée depuis %s", peer)
                await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
                return await _answer(writer, 403)
            if lease.closed or lease.connections >= MAX_CONNECTIONS:
                return
            lease.connections += 1
            counted = True
            lease.writers.add(writer)
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), IDLE_SECONDS)
            if lease.transferred > MAX_LEASE_BYTES:
                return await _answer(writer, 403)
            lease.transferred += len(head)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            tunnel = method == "CONNECT"
            parts = urlsplit("//" + target if tunnel else target)
            host = (parts.hostname or "").lower().rstrip(".")
            port = parts.port or (443 if tunnel else 80)
            if not host or parts.username or (not tunnel and parts.scheme != "http"):
                return await _answer(writer, 403)
            lease.seen.add(host)
            if host == CHECK_HOST and lease.check_page is not None and not tunnel:
                return await _answer(writer, 200, lease.check_page)
            odd_port = port not in lease.ports and host not in lease.private_hosts
            if odd_port or (host, port) == lease.refused_port or not lease.allows(host):
                lease.denied[host] += 1
                return await _answer(writer, 403)
            try:
                addresses = await asyncio.wait_for(safety.resolve_host(host, port), 5)
                checked = HostPolicy(None, lease.private_hosts).check_ips(host, addresses)
            except (BlockedDestination, OSError, TimeoutError):
                lease.denied[host] += 1
                return await _answer(writer, 403)
            if lease.closed:  # le rendu a pu finir pendant la résolution
                return
            upstream, remote = await asyncio.wait_for(asyncio.open_connection(checked[0], port), 10)
            if lease.closed:
                return
            lease.writers.add(remote)
            if tunnel:
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
                await _both(lease, (reader, remote), (upstream, writer))
            else:
                await self._forward(lease, lines, parts, reader, writer, upstream, remote)
        except (
            ValueError,
            OSError,
            TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            pass
        finally:
            if counted:
                lease.connections -= 1
            for stream in (writer, remote):
                if stream is not None:
                    lease.writers.discard(stream)
                    stream.close()

    async def _forward(self, lease, lines, parts, reader, writer, upstream, remote) -> None:
        """Une seule requête HTTP en clair par connexion : la suivante, qui peut
        viser un autre hôte, doit repasser le contrôle."""
        method = lines[0].split(" ", 1)[0]
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if (
            lease.page_ok is not None
            and _navigation(lines)
            and not lease.page_ok(f"http://{parts.netloc}{path}")
        ):
            lease.offpage += 1
            return await _answer(writer, 403)
        length = 0
        kept = []
        for line in lines[1:]:
            name, _, value = line.partition(":")
            lowered = name.strip().lower()
            if not line or lowered.startswith("proxy-") or lowered == "connection":
                continue
            if lowered == "transfer-encoding":
                return await _answer(writer, 403)
            if lowered == "content-length":
                length = int(value.strip())
            kept.append(line)
        if not 0 <= length <= MAX_BODY:
            return await _answer(writer, 403)
        request = "\r\n".join([f"{method} {path} HTTP/1.1", *kept, "Connection: close"])
        body = b""
        if length:
            body = await asyncio.wait_for(reader.readexactly(length), IDLE_SECONDS)
        if lease.closed:
            return
        lease.transferred += length
        remote.write(request.encode("latin-1") + b"\r\n\r\n" + body)
        await remote.drain()
        response = await asyncio.wait_for(upstream.readuntil(b"\r\n\r\n"), IDLE_SECONDS)
        lease.transferred += len(response)
        status, *headers = response[:-4].split(b"\r\n")
        headers = [h for h in headers if not h.lower().startswith(b"connection:")]
        writer.write(b"\r\n".join([status, *headers, b"Connection: close"]) + b"\r\n\r\n")
        await _both(lease, (upstream, writer), (reader, None))


def _navigation(lines: list[str]) -> bool:
    """Le navigateur demande un document (page ou cadre), pas une ressource."""
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if name.strip().lower() == "accept":
            return value.strip().lower().startswith("text/html")
    return False


async def _both(lease: Lease, *pipes) -> None:
    """Relaie jusqu'à la première fin, dans les limites du rendu."""

    async def pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter | None) -> None:
        while chunk := await asyncio.wait_for(source.read(32768), IDLE_SECONDS):
            lease.transferred += len(chunk)
            if lease.transferred > MAX_LEASE_BYTES:
                return
            if sink is not None:
                sink.write(chunk)
                await asyncio.wait_for(sink.drain(), IDLE_SECONDS)

    tasks = [asyncio.create_task(pipe(source, sink)) for source, sink in pipes]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _answer(writer: asyncio.StreamWriter, status: int, body: bytes = b"") -> None:
    reason = "OK" if status == 200 else "Forbidden"
    writer.write(
        f"HTTP/1.1 {status} {reason}\r\nContent-Type: text/html; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )
    await writer.drain()
