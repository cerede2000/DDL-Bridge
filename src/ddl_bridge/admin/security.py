"""Authentification, CSRF, limitation et journal de la console.

La clé d'administration existante ouvre une session (cookie ``HttpOnly``,
``SameSite=Strict``) ; les scripts gardent l'en-tête ``X-Api-Key``. Aucun Basic :
le navigateur le renverrait de lui-même d'un autre site.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from ddl_bridge.security import same_secret
from ddl_bridge.services import Services

log = logging.getLogger("ddl_bridge.admin")

COOKIE = "ddlb_admin"
MAX_SESSIONS = 32
AUDIT_KEPT = 500
AUDIT_REFUSALS_KEPT = 50  # des essais répétés n'effacent pas le reste du journal
_SAFE = frozenset({"GET", "HEAD"})


class RateLimit:
    """Fenêtre glissante par clé, bornée en nombre de clés."""

    def __init__(self, limit: int, window: float, max_keys: int = 1000) -> None:
        self.limit = limit
        self.window = window
        self.max_keys = max_keys
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def _recent(self, key: str) -> deque[float]:
        hits = self._hits.get(key)
        if hits is None:
            hits = self._hits[key] = deque()
            while len(self._hits) > self.max_keys:
                self._hits.popitem(last=False)
        limit = time.monotonic() - self.window
        while hits and hits[0] <= limit:
            hits.popleft()
        return hits

    def full(self, key: str) -> bool:
        return len(self._recent(key)) >= self.limit

    def hit(self, key: str) -> None:
        self._recent(key).append(time.monotonic())

    def check(self, key: str) -> None:
        if self.full(key):
            raise HTTPException(429, "trop_de_requetes", {"Retry-After": str(int(self.window))})
        self.hit(key)


@dataclass
class Session:
    csrf: str
    expires_at: float


@dataclass(frozen=True)
class Principal:
    via: str  # « session » ou « api_key »
    client: str
    ident: str  # clé de limitation


class AdminSecurity:
    """État en mémoire : un redémarrage ferme toutes les sessions."""

    def __init__(self, services: Services) -> None:
        self.services = services
        self.sessions: OrderedDict[str, Session] = OrderedDict()
        self.login_failures = RateLimit(8, 60)
        self.login_global = RateLimit(60, 60)
        self.requests = RateLimit(600, 60)
        self.costly = RateLimit(30, 60)  # recherches, tests, appels à RDT
        self.diagnostics = asyncio.Semaphore(2)  # recherches de diagnostic simultanées

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def open_session(self) -> tuple[str, Session]:
        now = time.time()
        for key in [k for k, s in self.sessions.items() if s.expires_at <= now]:
            del self.sessions[key]
        while len(self.sessions) >= MAX_SESSIONS:
            self.sessions.popitem(last=False)
        token = secrets.token_urlsafe(32)
        session = Session(secrets.token_urlsafe(32), now + self.services.settings.admin_session_ttl)
        self.sessions[self._digest(token)] = session
        return token, session

    def session(self, request: Request) -> Session | None:
        token = request.cookies.get(COOKIE)
        if not token:
            return None
        session = self.sessions.get(self._digest(token))
        if session is None or session.expires_at <= time.time():
            return None
        return session

    def close_session(self, request: Request) -> None:
        if token := request.cookies.get(COOKIE):
            self.sessions.pop(self._digest(token), None)

    def verify(self, request: Request, key: str | None) -> bool:
        """Compare la clé d'administration ; les échecs sont comptés et limités."""
        client = client_of(request)
        if self.login_failures.full(client) or self.login_global.full("tous"):
            raise HTTPException(429, "trop_de_tentatives", {"Retry-After": "60"})
        if same_secret(self.services.admin_key, key):
            return True
        self.login_failures.hit(client)
        self.login_global.hit("tous")
        self.audit("connexion", "refusee", client=client)
        return False

    def check_key(self, request: Request, key: str | None) -> None:
        if not self.verify(request, key):
            raise HTTPException(401, "cle_refusee")

    def authorize(self, request: Request) -> Principal:
        client = client_of(request)
        key = request.headers.get("x-api-key")
        if key is not None:
            self.check_key(request, key)
            principal = Principal("api_key", client, f"cle:{client}")
        else:
            session = self.session(request)
            if session is None:
                raise HTTPException(401, "non_connecte")
            if request.method not in _SAFE:
                check_origin(request, self.services)
                received = request.headers.get("x-csrf-token", "")
                if not hmac.compare_digest(session.csrf.encode(), received.encode()):
                    raise HTTPException(403, "csrf")
            principal = Principal("session", client, f"session:{session.csrf[:16]}")
        self.requests.check(principal.ident)
        return principal

    def audit(
        self,
        action: str,
        outcome: str,
        target: str = "",
        *,
        principal: Principal | None = None,
        client: str = "",
    ) -> None:
        """``target`` ne doit contenir ni secret ni lien."""
        client = principal.client if principal else client
        via = principal.via if principal else ""
        target = re.sub(r"[\x00-\x1f\x7f]", "?", target)[:200]
        log.info("administration : %s %s %s", action, target, outcome)
        db = self.services.db
        with db.transaction():
            db.execute(
                "INSERT INTO admin_audit (at, action, target, outcome, client, via) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (time.time(), action, target, outcome, client, via),
            )
            for match, kept in (("=", AUDIT_REFUSALS_KEPT), ("!=", AUDIT_KEPT)):
                db.execute(
                    f"DELETE FROM admin_audit WHERE outcome {match} 'refusee' AND id NOT IN "  # noqa: S608
                    f"(SELECT id FROM admin_audit WHERE outcome {match} 'refusee' "
                    "ORDER BY id DESC LIMIT ?)",
                    (kept,),
                )


def client_of(request: Request) -> str:
    return request.client.host if request.client else "?"


def is_https(request: Request) -> bool:
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return (forwarded or request.url.scheme) == "https"


def check_origin(request: Request, services: Services) -> None:
    """Un navigateur annonce l'origine d'une écriture ; elle doit être la nôtre."""
    origin = request.headers.get("origin")
    if origin is None:
        return  # hors navigateur ; le jeton CSRF reste exigé
    allowed = {
        request.headers.get("host", ""),
        request.headers.get("x-forwarded-host", "").split(",")[0].strip(),
        urlsplit(services.settings.public_url).netloc,
    }
    if urlsplit(origin).netloc.lower() not in {a.lower() for a in allowed if a}:
        raise HTTPException(403, "origine_refusee")
