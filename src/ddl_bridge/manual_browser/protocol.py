"""Small, closed protocol for the manual browser and its egress proxy."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

WIDTH, HEIGHT = 1120, 720
MAX_FRAME = 1_500_000
MAX_TTL = 900
MAX_HOSTS = 32
HOST = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
KEYS = frozenset(
    {
        "Backspace",
        "Delete",
        "Enter",
        "Tab",
        "Shift+Tab",
        "Escape",
        "ArrowLeft",
        "ArrowRight",
        "ArrowUp",
        "ArrowDown",
        "Home",
        "End",
        "PageUp",
        "PageDown",
        "Space",
        "Control+a",
        "Control+Backspace",
    }
)


def valid_host(host: str) -> bool:
    # Exact DNS names only; never IP literals, wildcards or internal single labels.
    return bool(HOST.fullmatch(host)) and not host.rsplit(".", 1)[-1].isdigit()


def allowed_url(value: str, hosts: tuple[str, ...]) -> bool:
    try:
        p = urlsplit(value)
        return bool(
            p.scheme == "https"
            and p.hostname in hosts
            and p.port in (None, 443)
            and not p.username
            and not p.password
        )
    except ValueError:
        return False


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Start(Strict):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    url: str = Field(max_length=1000)
    hosts: tuple[str, ...] = Field(min_length=1, max_length=MAX_HOSTS)
    expires_at: float
    grant: str = Field(default="", max_length=8192)  # signé par le bridge

    @model_validator(mode="after")
    def check(self):
        if any(not valid_host(h) for h in self.hosts):
            raise ValueError("invalid_host")
        if not allowed_url(self.url, self.hosts):
            raise ValueError("invalid_url")
        parsed = urlsplit(self.url)
        if parsed.query or parsed.fragment or any(c.isspace() or c == "\\" for c in self.url):
            raise ValueError("invalid_url")
        if not time.time() < self.expires_at <= time.time() + MAX_TTL + 1:
            raise ValueError("invalid_expiry")
        return self


class Input(Strict):
    kind: str = Field(pattern=r"^(click|down|move|up|scroll|key|text|reload|back)$")
    x: int | None = Field(default=None, ge=0, lt=WIDTH)
    y: int | None = Field(default=None, ge=0, lt=HEIGHT)
    delta: int | None = Field(default=None, ge=-1200, le=1200)
    key: str | None = Field(default=None, max_length=30)
    text: str | None = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def check(self):
        required = {
            "click": {"x", "y"},
            "down": {"x", "y"},
            "move": {"x", "y"},
            "up": {"x", "y"},
            "scroll": {"x", "y", "delta"},
            "key": {"key"},
            "text": {"text"},
            "reload": set(),
            "back": set(),
        }[self.kind]
        present = {k for k in ("x", "y", "delta", "key", "text") if getattr(self, k) is not None}
        if present != required or (self.kind == "key" and self.key not in KEYS):
            raise ValueError("invalid_input")
        if self.kind == "text" and (not self.text or any(ord(c) < 32 for c in self.text)):
            raise ValueError("invalid_input")
        return self


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def grant(key: str, start: Start) -> str:
    payload = _b64(
        json.dumps(
            {"id": start.id, "hosts": start.hosts, "exp": int(start.expires_at)},
            separators=(",", ":"),
        ).encode()
    )
    return f"{payload}.{hmac.new(key.encode(), payload.encode(), hashlib.sha256).hexdigest()}"


def verify_grant(key: str, value: str, ident: str, host: str) -> int:
    if len(value) > 8192:
        raise ValueError("bad_grant")
    payload, signature = value.split(".", 1)
    expected = hmac.new(key.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise ValueError("bad_grant")
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    exp = data["exp"]
    if (
        data["id"] != ident
        or not isinstance(exp, int)
        or not time.time() < exp <= time.time() + MAX_TTL + 1
        or host not in data["hosts"]
        or not valid_host(host)
        or len(data["hosts"]) > MAX_HOSTS
    ):
        raise ValueError("bad_grant")
    return exp
