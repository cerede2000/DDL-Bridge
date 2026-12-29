"""Public, anonymous GET-only rendering contract. No browser/session secrets."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from ddl_bridge.net.http import Fetched


class RenderFailure(StrEnum):
    DISABLED = "disabled"
    INSTANCE_DENIED = "instance_denied"
    UNSAFE_EGRESS = "unsafe_egress"
    DESTINATION_DENIED = "destination_denied"
    NOT_HTML = "not_html"
    HTTP_ERROR = "http_error"
    HUMAN_VERIFICATION = "human_verification"
    AUTHENTICATION_REQUIRED = "authentication_required"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    INVALID_RESPONSE = "invalid_response"
    TOO_LARGE = "too_large"


@dataclass(frozen=True)
class RenderCapability:
    allowed: bool
    reason: RenderFailure | None = None


@dataclass(frozen=True)
class RenderResult:
    """Private to the calling plugin: never publish content or URLs as diagnostics."""

    source_status: int
    status: int | None = None
    final_url: str | None = field(default=None, repr=False)
    content: bytes = field(default=b"", repr=False)
    content_type: str | None = None
    truncated: bool = False
    duration_ms: int = 0
    failure: RenderFailure | None = None
    retry_after: float | None = None

    @property
    def ok(self) -> bool:
        return self.failure is None and not self.truncated and bool(self.content)

    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


class PageRenderer(Protocol):
    async def capability(self, url: str) -> RenderCapability:
        """Check configured permission and DNS, not a remote availability probe."""
        ...

    async def render(self, source: Fetched) -> RenderResult:
        """Render a public HTML GET already received by direct HTTP.

        Only call for a known JavaScript requirement. Cancellation propagates;
        predictable failures are returned as RenderFailure, not exceptions.
        """
        ...
