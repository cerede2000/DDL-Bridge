"""Rendu JavaScript optionnel par FlareSolverr, pour les pages autorisées.

Jamais appelé pour un CAPTCHA, un 403 ou un 429. Aucun cookie, en-tête ou
secret n'est transmis. Chaque appel utilise une instance temporaire du
navigateur, détruite à la fin (pas de session persistante).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

from ddl_bridge.net.http import DomainLimiter, FetchError, SafeHttp
from ddl_bridge.net.safety import BlockedDestination, HostPolicy, host_matches, resolve_host

log = logging.getLogger("ddl_bridge.renderer")


@dataclass
class Rendered:
    url: str
    html: str


class BrowserRenderer(Protocol):
    def allows(self, url: str) -> bool: ...

    async def render(
        self, url: str, private_hosts: frozenset[str] = frozenset()
    ) -> Rendered | None: ...

    async def close(self) -> None: ...


class FlareSolverrRenderer:
    def __init__(
        self,
        endpoint: str,
        *,
        allowed_hosts: tuple[str, ...],
        timeout_ms: int = 20000,
        concurrency: int = 1,
    ) -> None:
        self.endpoint = endpoint
        self.allowed_hosts = allowed_hosts
        self.timeout_ms = timeout_ms
        host = urlsplit(endpoint).hostname or ""
        self.http = SafeHttp(
            HostPolicy((host,), frozenset({host})),
            DomainLimiter(concurrency),
            timeout=timeout_ms / 1000 + 5,
        )
        self._semaphore = asyncio.Semaphore(max(1, concurrency))

    def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        return parts.scheme in ("http", "https") and any(
            host_matches(host, d) for d in self.allowed_hosts
        )

    async def render(
        self, url: str, private_hosts: frozenset[str] = frozenset()
    ) -> Rendered | None:
        if not self.allows(url):
            return None
        parts = urlsplit(url)
        try:
            # Le navigateur a sa propre résolution : on refuse au moins les
            # destinations internes non déclarées par l'instance. Le filtrage
            # des sous-ressources est fait par le proxy de sortie.
            HostPolicy(None, private_hosts).check_ips(
                parts.hostname or "", await resolve_host(parts.hostname or "", parts.port or 443)
            )
            async with self._semaphore:
                response = await self.http.post(
                    self.endpoint,
                    json_body={
                        "cmd": "request.get",
                        "url": url,
                        "maxTimeout": self.timeout_ms,
                        "disableMedia": True,
                    },
                    max_bytes=2 * 1024 * 1024,
                    follow_redirects=False,
                )
            data = response.json()
            if response.status != 200 or data.get("status") != "ok":
                return None
            solution = data.get("solution") or {}
            final = str(solution.get("url") or url)
            if not self.allows(final):
                return None
            return Rendered(final, str(solution.get("response") or ""))
        except (FetchError, BlockedDestination, ValueError, OSError) as exc:
            log.warning("rendu indisponible (%s)", type(exc).__name__)
            return None

    async def close(self) -> None:
        await self.http.close()
