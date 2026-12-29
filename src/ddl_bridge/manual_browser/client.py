"""Bridge-side controller: browser leases are bound to an administrator and a DB generation."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field

import httpx

from ddl_bridge.manual_browser.protocol import MAX_FRAME, MAX_TTL, Input, Start, grant

IDLE = 120
LIMIT = 2


class BrowserError(Exception):
    pass


@dataclass
class Lease:
    interaction: str
    generation: int
    owner: str
    fingerprint: str
    expires_at: float
    remote: str = field(default_factory=lambda: uuid.uuid4().hex)
    last: float = field(default_factory=time.monotonic)
    ready: bool = False
    closing: bool = False
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class ManualBrowser:
    def __init__(self, base: str, key: str, egress_key: str = ""):
        self.egress_key = egress_key
        self.http = httpx.AsyncClient(
            base_url=base.rstrip("/"),
            headers={"Authorization": "Bearer " + key},
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(15, connect=3),
            limits=httpx.Limits(max_connections=5, max_keepalive_connections=2),
        )
        self.leases: dict[str, Lease] = {}

    def lease(self, interaction: str) -> Lease | None:
        return self.leases.get(interaction)

    def allocate(
        self, ident: str, generation: int, owner: str, fingerprint: str, expires_at: float
    ) -> Lease:
        if ident in self.leases or len(self.leases) >= LIMIT:
            raise BrowserError("navigateur_occupe")
        expires = min(expires_at, time.time() + MAX_TTL)
        if expires <= time.time():
            raise BrowserError("interaction_expiree")
        lease = Lease(ident, generation, owner, fingerprint, expires)
        self.leases[ident] = lease
        return lease

    def current(self, lease: Lease) -> bool:
        return (
            self.leases.get(lease.interaction) is lease
            and not lease.closing
            and lease.expires_at > time.time()
            and time.monotonic() - lease.last < IDLE
        )

    async def start(self, lease: Lease, url: str, hosts: tuple[str, ...]) -> None:
        spec = Start(id=lease.remote, url=url, hosts=hosts, expires_at=lease.expires_at)
        if self.egress_key:
            spec.grant = grant(self.egress_key, spec)
        try:
            async with lease.lock:
                response = await self.http.post(
                    "/sessions", json=spec.model_dump(mode="json"), timeout=40
                )
                if response.status_code != 200 or not self.current(lease):
                    if lease.closing:  # ouverte après la demande de fermeture
                        await self._delete(lease)
                    raise BrowserError("navigateur_indisponible")
                lease.ready = True
                lease.last = time.monotonic()
        except httpx.HTTPError:
            raise BrowserError("navigateur_indisponible") from None

    async def input(self, lease: Lease, event: Input):
        async with lease.lock:
            if not self.current(lease) or not lease.ready:
                raise BrowserError("session_inactive")
            try:
                response = await self.http.post(
                    f"/sessions/{lease.remote}/input", json=event.model_dump(exclude_none=True)
                )
                if response.status_code != 200 or not self.current(lease):
                    raise BrowserError("operation_navigateur_refusee")
                lease.last = time.monotonic()
            except httpx.HTTPError:
                raise BrowserError("navigateur_indisponible") from None

    async def frame(self, lease: Lease) -> bytes:
        async with lease.lock:
            if not self.current(lease) or not lease.ready:
                raise BrowserError("session_inactive")
            try:
                async with self.http.stream("GET", f"/sessions/{lease.remote}/frame") as response:
                    if (
                        response.status_code != 200
                        or response.headers.get("content-type", "").split(";")[0] != "image/jpeg"
                    ):
                        raise BrowserError("image_indisponible")
                    result = bytearray()
                    async for chunk in response.aiter_bytes():
                        result.extend(chunk)
                        if len(result) > MAX_FRAME:
                            raise BrowserError("image_trop_grande")
                if not result.startswith(b"\xff\xd8") or not self.current(lease):
                    raise BrowserError("image_invalide")
                return bytes(result)
            except httpx.HTTPError:
                raise BrowserError("navigateur_indisponible") from None

    async def _delete(self, lease: Lease) -> None:
        try:
            await self.http.delete(f"/sessions/{lease.remote}", timeout=12)
        except httpx.HTTPError:
            pass  # remote TTL and idle limit remain mandatory

    async def close_lease(self, lease: Lease):
        if lease.closing:
            await lease.closed.wait()
            return
        lease.closing = True
        try:
            # Sans le verrou du bail : une ouverture en cours peut le tenir
            # longtemps, et la route appelante tient la barrière de configuration.
            await self._delete(lease)
        finally:
            if self.leases.get(lease.interaction) is lease:
                self.leases.pop(lease.interaction)
            lease.closed.set()

    async def close(self):
        await asyncio.gather(*(self.close_lease(lease) for lease in tuple(self.leases.values())))
        await self.http.aclose()
