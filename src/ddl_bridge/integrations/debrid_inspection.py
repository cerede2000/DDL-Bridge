"""An operation-scoped, metadata-only inspection foundation.

No HTTP adapter, credentials, RDT call or production wiring. The core must
supply an authorized metadata backend and bind its lifetime to the effective
instance, account generation, profile and operation. Never share across them.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from ddl_bridge.sdk.debrid import DebridInspector, DebridSource, Inspection, InspectionIntent

SourceKey = tuple[str, str, str, str, str, int | None, int | None]


@dataclass
class _Flight:
    task: asyncio.Task[Inspection]
    waiters: int = 0


class InspectionSession:
    """Bounded single-flight for identical requests within one core operation.

    The authorizer is mandatory, including for a standard link. It must enforce
    the effective authorization policy; the backend must use officially allowed
    metadata operations and enforce network safety. No backend is enabled here.
    """

    def __init__(
        self,
        *,
        intent: InspectionIntent,
        authorize: Callable[[DebridSource], Awaitable[bool]],
        backend: Callable[[DebridSource], Awaitable[Inspection]],
        is_current: Callable[[], bool],
        timeout_seconds: float,
        max_requests: int = 64,
        concurrency: int = 4,
    ) -> None:
        if (
            intent not in ("search", "grab")
            or isinstance(timeout_seconds, bool)
            or type(concurrency) is not int
            or type(max_requests) is not int
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 60
            or not 1 <= concurrency <= max_requests <= 1000
        ):
            raise ValueError("invalid inspection limits")
        self._intent = intent
        self._authorize = authorize
        self._backend = backend
        self._is_current = is_current
        self._deadline = asyncio.get_running_loop().time() + timeout_seconds
        self._limit = asyncio.Semaphore(concurrency)
        self._remaining = max_requests
        self._closed = False
        self._bound = False
        self._retry_until = 0.0
        self._flights: dict[SourceKey, _Flight] = {}
        self._ready: dict[SourceKey, Inspection] = {}

    def _current(self) -> bool:
        try:
            return not self._closed and self._is_current() is True
        except Exception:
            return False

    def _retry(self) -> Inspection | None:
        remaining = self._retry_until - asyncio.get_running_loop().time()
        if remaining > 0:
            return Inspection(state="rate_limited", retry_after=min(remaining, 86400))
        return None

    async def _run(self, source: DebridSource) -> Inspection:
        try:
            async with asyncio.timeout_at(self._deadline), self._limit:
                if blocked := self._retry():
                    return blocked
                if not self._current() or await self._authorize(source) is not True:
                    return Inspection(state="denied")
                if not self._current():
                    return Inspection(state="expired")
                if blocked := self._retry():
                    return blocked
                raw = await self._backend(source)
                if asyncio.get_running_loop().time() >= self._deadline:
                    return Inspection(state="timeout")
                try:
                    result = Inspection.model_validate(raw)
                except (ValueError, TypeError):
                    return Inspection(state="invalid_response")
                if not self._current():
                    return Inspection(state="expired")
                if result.state == "ready" and (
                    result.expires_at is None or result.expires_at <= time.time()
                ):
                    return Inspection(state="expired")
                if result.state == "rate_limited":
                    # No automatic retry. Even queued requests stop until the
                    # service allows another call within this operation.
                    delay = result.retry_after if result.retry_after is not None else 1.0
                    self._retry_until = max(
                        self._retry_until, asyncio.get_running_loop().time() + delay
                    )
                return result
        except TimeoutError:
            return Inspection(state="timeout")
        except Exception:
            # Arbitrary upstream errors can embed URLs, credentials or bodies.
            return Inspection(state="unavailable")

    async def inspect(self, source: DebridSource, *, intent: InspectionIntent) -> Inspection:
        if intent != self._intent or not self._current():
            return Inspection(state="denied")
        if asyncio.get_running_loop().time() >= self._deadline:
            return Inspection(state="timeout")
        try:
            source = DebridSource.model_validate(source)
        except (ValueError, TypeError):
            return Inspection(state="invalid_response")
        key = (
            source.release_ref,
            source.origin_ref,
            source.kind,
            source.url,
            source.package,
            source.part,
            source.parts_total,
        )
        cached = self._ready.get(key)
        if cached is not None:
            if cached.expires_at is not None and cached.expires_at > time.time():
                return cached
            self._ready.pop(key, None)
        if blocked := self._retry():
            return blocked
        flight = self._flights.get(key)
        if flight is None:
            if self._remaining <= 0:
                return Inspection(state="budget_exhausted")
            self._remaining -= 1
            flight = _Flight(asyncio.create_task(self._run(source)))
            self._flights[key] = flight
        flight.waiters += 1
        try:
            result = await asyncio.shield(flight.task)
            if not self._current():
                return Inspection(state="expired")
            if asyncio.get_running_loop().time() >= self._deadline:
                return Inspection(state="timeout")
            if result.state == "ready":
                if result.expires_at is None or result.expires_at <= time.time():
                    return Inspection(state="expired")
                self._ready[key] = result
            return result
        finally:
            flight.waiters -= 1
            if flight.waiters == 0:
                self._flights.pop(key, None)
                if not flight.task.done():
                    flight.task.cancel()
                    await asyncio.gather(flight.task, return_exceptions=True)

    async def close(self) -> None:
        """Invalidate all metadata and stop pending work (also on config reload)."""
        self._closed = True
        self._ready.clear()
        tasks = [flight.task for flight in self._flights.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._flights.clear()


class _ContextInspector:
    """Only inspection, not the administrative binding operation."""

    def __init__(self, current: ContextVar[InspectionSession | None]) -> None:
        self._current = current

    async def inspect(self, source: DebridSource, *, intent: InspectionIntent) -> Inspection:
        session = self._current.get()
        if session is None:
            return Inspection(state="disabled")
        return await session.inspect(source, intent=intent)


class InspectionBinding:
    """One instance-owned façade, with a different lease in each core operation.

    The registry can expose inspector once. Only the core owns use(); it must
    construct the matching account/profile/policy session. A child task that
    inherited the context cannot use it after the owning operation has closed.
    """

    def __init__(self) -> None:
        self._current: ContextVar[InspectionSession | None] = ContextVar(
            "inspection_session", default=None
        )
        self.inspector: DebridInspector = _ContextInspector(self._current)

    @asynccontextmanager
    async def use(self, session: InspectionSession) -> AsyncIterator[None]:
        # A session belongs to exactly one scope, never nested or shared.
        if self._current.get() is not None or session._closed or session._bound:
            raise RuntimeError("inspection session cannot be reused or nested")
        session._bound = True
        token = self._current.set(session)
        try:
            yield
        finally:
            self._current.reset(token)
            await session.close()
