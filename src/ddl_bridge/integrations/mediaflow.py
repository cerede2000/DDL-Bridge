"""MediaFlow existant : URL chiffrée générée côté serveur pour les flux à en-têtes
secrets. Sans MediaFlow configuré, ces flux sont rendus indisponibles.
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from ddl_bridge.net.http import DomainLimiter, FetchError, SafeHttp
from ddl_bridge.net.safety import BlockedDestination, HostPolicy

log = logging.getLogger("ddl_bridge.mediaflow")


class MediaFlow:
    def __init__(self, base_url: str, api_password: str) -> None:
        self.base = base_url.rstrip("/")
        self.password = api_password
        host = urlsplit(base_url).hostname or ""
        self.http = SafeHttp(HostPolicy((host,), frozenset({host})), DomainLimiter(4), timeout=8)

    async def close(self) -> None:
        await self.http.close()

    async def encrypted_url(
        self, destination: str, headers: dict[str, str], *, hls: bool, expires_in: int = 6 * 3600
    ) -> str | None:
        endpoint = "/proxy/hls/manifest.m3u8" if hls else "/proxy/stream"
        payload = {
            "mediaflow_proxy_url": self.base,
            "endpoint": endpoint,
            "destination_url": destination,
            "request_headers": headers,
            "api_password": self.password,
            "expiration": expires_in,
        }
        try:
            response = await self.http.post(
                f"{self.base}/generate_url", json_body=payload, follow_redirects=False
            )
            url = response.json().get("url") if response.status == 200 else None
        except (FetchError, BlockedDestination, ValueError, AttributeError) as exc:
            log.warning("MediaFlow indisponible (%s)", type(exc).__name__)
            return None
        # Refus si la réponse contient les secrets en clair.
        if not url or any(value and value in url for value in (*headers.values(), self.password)):
            return None
        return url
