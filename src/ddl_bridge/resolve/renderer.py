"""Central anonymous renderer. An unverified external browser fails closed."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from urllib.parse import urlsplit

from ddl_bridge.net.http import (
    DomainLimiter,
    Fetched,
    FetchError,
    RateLimited,
    ResponseTooLarge,
    SafeHttp,
    parse_retry_after,
)
from ddl_bridge.net.safety import BlockedDestination, HostPolicy, host_matches
from ddl_bridge.resolve.pages import analyze_page
from ddl_bridge.sdk import ResolutionState as State
from ddl_bridge.sdk.rendering import RenderCapability, RenderResult
from ddl_bridge.sdk.rendering import RenderFailure as Failure

MAX_HTML = 512 * 1024
MAX_ENVELOPE = 2 * 1024 * 1024


class FlareSolverrRenderer:
    def __init__(
        self,
        endpoint: str,
        *,
        allowed_hosts: tuple[str, ...],
        timeout_ms: int = 20000,
        concurrency: int = 1,
        egress_verified: bool = False,
    ) -> None:
        self.endpoint = endpoint
        self.allowed_hosts = allowed_hosts
        self.timeout_ms = timeout_ms
        self.egress_verified = egress_verified
        host = urlsplit(endpoint).hostname or ""
        self.http = SafeHttp(
            HostPolicy((host,), frozenset({host})),
            DomainLimiter(concurrency),
            timeout=timeout_ms / 1000 + 5,
            max_attempts=1,
        )
        self._semaphore = asyncio.Semaphore(max(1, concurrency))
        self._inflight: set[asyncio.Task[RenderResult]] = set()

    def allows(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
            HostPolicy(self.allowed_hosts).check_url(url)
            return parts.port in (None, 80, 443) and not parts.fragment and not parts.query
        except (ValueError, BlockedDestination):
            return False

    async def request(self, source: Fetched) -> RenderResult:
        """Keep the central slot until an already submitted request completes.

        Cancelling the search cannot cancel Chromium remotely; no follow-up is
        returned to that search. Work still in the queue is cancelled normally.
        """
        try:
            async with asyncio.timeout(self.timeout_ms / 1000 + 1):
                await self._semaphore.acquire()
                task = asyncio.create_task(self._transport(source))
                self._inflight.add(task)
                task.add_done_callback(self._finish)
                return await asyncio.shield(task)
        except TimeoutError:
            return RenderResult(source.status, failure=Failure.TIMEOUT)

    def _finish(self, task: asyncio.Task[RenderResult]) -> None:
        self._inflight.discard(task)
        self._semaphore.release()
        if not task.cancelled():
            task.exception()  # collect abandoned task exceptions

    async def _transport(self, source: Fetched) -> RenderResult:
        try:
            async with asyncio.timeout(self.timeout_ms / 1000 + 1):
                response = await self.http.post(
                    self.endpoint,
                    json_body={
                        "cmd": "request.get",
                        "url": source.url,
                        "maxTimeout": self.timeout_ms,
                        "disableMedia": True,
                    },
                    max_bytes=MAX_ENVELOPE,
                    follow_redirects=False,
                )
            if response.status != 200:
                return RenderResult(source.status, failure=Failure.UNAVAILABLE)
            data = response.json()
            if not isinstance(data, dict):
                return RenderResult(source.status, failure=Failure.INVALID_RESPONSE)
            if data.get("status") != "ok":
                return RenderResult(source.status, failure=Failure.UNAVAILABLE)
            solution = data.get("solution")
            if not isinstance(solution, dict):
                return RenderResult(source.status, failure=Failure.INVALID_RESPONSE)
            final, html, status = (
                solution.get("url"),
                solution.get("response"),
                solution.get("status"),
            )
            if not isinstance(final, str) or not isinstance(html, str):
                return RenderResult(source.status, failure=Failure.INVALID_RESPONSE)
            status = status if type(status) is int and 100 <= status <= 599 else None
            content = html.encode("utf-8")
            truncated = len(content) > MAX_HTML
            return RenderResult(
                source.status,
                status,
                final,
                content[:MAX_HTML],
                "text/html",
                truncated,
                failure=Failure.TOO_LARGE if truncated else None,
            )
        except TimeoutError:
            return RenderResult(source.status, failure=Failure.TIMEOUT)
        except RateLimited as exc:
            return RenderResult(
                source.status, failure=Failure.RATE_LIMITED, retry_after=exc.retry_after
            )
        except ResponseTooLarge:
            return RenderResult(source.status, failure=Failure.TOO_LARGE, truncated=True)
        except (FetchError, BlockedDestination, OSError):
            return RenderResult(source.status, failure=Failure.UNAVAILABLE)
        except (ValueError, TypeError):
            return RenderResult(source.status, failure=Failure.INVALID_RESPONSE)

    async def close(self) -> None:
        if self._inflight:
            await asyncio.gather(*self._inflight, return_exceptions=True)
        await self.http.close()


class ScopedRenderer:
    """A per-instance capability over the single central renderer.

    Global egress is static: render only when its entire allowlist is contained
    in this instance's domains. No private IP exceptions for a browser.
    """

    def __init__(
        self,
        backend: FlareSolverrRenderer | None,
        policy: HostPolicy,
        enabled: bool,
        limiter: DomainLimiter,
    ) -> None:
        self.backend = backend
        self.policy = HostPolicy(policy.allowed_domains or ())
        self.enabled = enabled
        self.limiter = limiter

    async def capability(self, url: str) -> RenderCapability:
        backend = self.backend
        if not self.enabled:
            return RenderCapability(False, Failure.INSTANCE_DENIED)
        if backend is None:
            return RenderCapability(False, Failure.DISABLED)
        if not backend.egress_verified:
            return RenderCapability(False, Failure.UNSAFE_EGRESS)
        # A browser with a wider global ACL could request another instance's
        # domains as subresources, even if its final main document is allowed.
        if not all(
            any(host_matches(d, allowed) for allowed in self.policy.allowed_domains or ())
            for d in backend.allowed_hosts
        ):
            return RenderCapability(False, Failure.UNSAFE_EGRESS)
        try:
            if not backend.allows(url):
                raise BlockedDestination("destination interdite")
            await self.policy.check_destination(url)
        except (BlockedDestination, ValueError, OSError):
            return RenderCapability(False, Failure.DESTINATION_DENIED)
        return RenderCapability(True)

    async def render(self, source: Fetched) -> RenderResult:
        started = time.monotonic()
        result = await self._render(source)
        return replace(result, duration_ms=int((time.monotonic() - started) * 1000))

    async def _render(self, source: Fetched) -> RenderResult:
        if source.status == 429:
            return RenderResult(
                source.status,
                failure=Failure.RATE_LIMITED,
                retry_after=parse_retry_after(source.headers.get("retry-after")),
            )
        if source.status != 200:
            return RenderResult(source.status, failure=Failure.HTTP_ERROR)
        if not source.anonymous_get:
            return RenderResult(source.status, failure=Failure.AUTHENTICATION_REQUIRED)
        if source.truncated:
            return RenderResult(source.status, failure=Failure.TOO_LARGE, truncated=True)
        if source.content_type not in ("text/html", "application/xhtml+xml"):
            return RenderResult(source.status, failure=Failure.NOT_HTML)
        page = analyze_page(source.text(), source.url, ())
        if (
            page.state == State.INTERACTION_REQUIRED
            or source.headers.get("cf-mitigated") == "challenge"
        ):
            return RenderResult(source.status, failure=Failure.HUMAN_VERIFICATION)
        if page.state == State.AUTH_REQUIRED:
            return RenderResult(source.status, failure=Failure.AUTHENTICATION_REQUIRED)
        cap = await self.capability(source.url)
        if not cap.allowed:
            return RenderResult(source.status, failure=cap.reason)
        assert self.backend is not None
        host = self.policy.check_url(source.url)
        try:
            self.limiter.check(host)
            async with asyncio.timeout(self.backend.timeout_ms / 1000 + 2):
                async with self.limiter.semaphore(host):
                    result = await self.backend.request(source)
        except RateLimited as exc:
            return RenderResult(
                source.status, failure=Failure.RATE_LIMITED, retry_after=exc.retry_after
            )
        except TimeoutError:
            return RenderResult(source.status, failure=Failure.TIMEOUT)
        if result.final_url and not (await self.capability(result.final_url)).allowed:
            return RenderResult(source.status, result.status, failure=Failure.DESTINATION_DENIED)
        if result.failure is not None:
            return replace(result, content=b"", final_url=None)
        if result.status == 429:
            self.limiter.pause(host, 30)
            return RenderResult(source.status, result.status, failure=Failure.RATE_LIMITED)
        if result.status is not None and result.status != 200:
            return RenderResult(source.status, result.status, failure=Failure.HTTP_ERROR)
        if not result.content or not result.final_url:
            return RenderResult(source.status, result.status, failure=Failure.INVALID_RESPONSE)
        after = analyze_page(result.text(), result.final_url, ())
        if after.state in (State.INTERACTION_REQUIRED, State.AUTH_REQUIRED):
            return RenderResult(
                source.status,
                result.status,
                failure=(
                    Failure.HUMAN_VERIFICATION
                    if after.state == State.INTERACTION_REQUIRED
                    else Failure.AUTHENTICATION_REQUIRED
                ),
            )
        return result
