"""Experimental SDK 1.2: metadata-only inspection, never a delivery grant."""

from __future__ import annotations

from typing import Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

InspectionIntent = Literal["search", "grab"]
InspectionState = Literal[
    "ready",
    "disabled",
    "denied",
    "unsupported_host",
    "unavailable",
    "not_found",
    "ambiguous",
    "authentication_required",
    "human_verification",
    "rate_limited",
    "timeout",
    "invalid_response",
    "expired",
    "budget_exhausted",
]


class _Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        hide_input_in_errors=True,
        revalidate_instances="always",
    )


class DebridSource(_Contract):
    """Private source reference, not a resolved link. Never log the input."""

    release_ref: str = Field(min_length=1, max_length=512, repr=False)
    origin_ref: str = Field(min_length=1, max_length=512, repr=False)
    kind: Literal["standard", "redirector"] = "standard"
    url: str = Field(min_length=1, max_length=4096, repr=False, exclude=True)
    package: str = Field(default="", max_length=256, repr=False)
    part: int | None = Field(default=None, ge=1, le=1000)
    parts_total: int | None = Field(default=None, ge=1, le=1000)

    @field_validator("url")
    @classmethod
    def _https(cls, value: str) -> str:
        # Syntax only. The core must separately authorize the origin and ensure
        # destination safety. This check is not a DNS or SSRF guarantee.
        try:
            parts = urlsplit(value)
            if (
                parts.scheme == "https"
                and parts.hostname
                and parts.port in (None, 443)
                and parts.username is None
                and parts.password is None
                and not parts.fragment
                and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in value)
            ):
                return value
        except ValueError:
            pass
        raise ValueError("invalid source reference")

    @model_validator(mode="after")
    def _multipart(self) -> DebridSource:
        if (self.part is None) != (self.parts_total is None):
            raise ValueError("incomplete multipart reference")
        if self.part is not None and (
            self.parts_total is None or self.part > self.parts_total or not self.package
        ):
            raise ValueError("invalid multipart reference")
        return self


class InspectionFile(_Contract):
    """File metadata only; opaque_id cannot authorize any subsequent operation."""

    opaque_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$", repr=False)
    filename: str = Field(min_length=1, max_length=512, repr=False)
    size: int | None = Field(default=None, gt=0, le=2**63 - 1)
    available: bool

    @field_validator("filename")
    @classmethod
    def _basename(cls, value: str) -> str:
        if value in (".", "..") or any(c in "/\\:" or ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("invalid filename")
        return value


class Inspection(_Contract):
    """Expurgated, bounded metadata; no key, URL, account or response body."""

    state: InspectionState
    files: tuple[InspectionFile, ...] = Field(default=(), max_length=32, repr=False)
    expires_at: int | None = Field(default=None, gt=0)
    http_status: int | None = Field(default=None, ge=100, le=599)
    retry_after: float | None = Field(default=None, ge=0, le=86400, allow_inf_nan=False)

    @model_validator(mode="after")
    def _consistent(self) -> Inspection:
        if self.state == "ready":
            if self.expires_at is None or not any(f.available for f in self.files):
                raise ValueError("ready requires available files and an expiry")
            if len({f.opaque_id for f in self.files}) != len(self.files):
                raise ValueError("duplicate file identity")
            if self.retry_after is not None:
                raise ValueError("ready cannot request a retry")
            if self.http_status is not None and not 200 <= self.http_status < 300:
                raise ValueError("ready requires a successful HTTP status when known")
        elif self.files or self.expires_at is not None:
            raise ValueError("failed inspection cannot contain file results")
        return self


class DebridInspector(Protocol):
    async def inspect(self, source: DebridSource, *, intent: InspectionIntent) -> Inspection:
        """Get metadata only. Cancellation propagates; no download or delivery."""
        ...
