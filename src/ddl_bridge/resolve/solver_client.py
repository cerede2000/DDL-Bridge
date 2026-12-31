"""Client HTTP du service turnsolver : le seul code qui connaît son API.

Contrats lus sur turnsolver 0.2 (``docs/USAGE.md``) : ``/v1`` compatible
FlareSolverr, ``/resolve`` (dl-protect), ``/loadix/*`` et ``/health``. Aucune
authentification : le service reste sur un réseau Docker interne.

Aucune politique ici (domaines, ``allow_render``, files, coupe-circuit) : voir
``resolve.renderer``. Les échecs sont des ``SolverError`` à code court ; ni
adresse, ni identifiant, ni texte du service n'y entrent.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import urlencode, urlsplit

from ddl_bridge.net.http import (
    DomainLimiter,
    Fetched,
    FetchError,
    ResponseTooLarge,
    SafeHttp,
    unobserved,
)
from ddl_bridge.net.safety import BlockedDestination, HostPolicy
from ddl_bridge.sdk.solver import ResolvedLink, SolverError, TurnsolverResponse

MAX_ENVELOPE = 2 * 1024 * 1024  # réponse /v1
MAX_ANSWER = 256 * 1024  # réponse d'un autre endpoint
MAX_CALL_SECONDS = 200.0  # plus long que les bornes de turnsolver (180 s)
RESOLVE_SECONDS = 185.0  # /resolve est borné à 180 s par le service
TOKEN_SECONDS = 155.0  # jeton Turnstile : 150 s côté service
LOGIN_SECONDS = 190.0
CONTROL_SECONDS = 10.0  # santé et sessions
MAX_URL = 2048
# Endpoints du cœur : ``/v1`` contournerait les contrôles de destination.
RESERVED_ENDPOINTS = frozenset(
    {"v1", "resolve", "health", "metrics", "docs", "redoc", "openapi.json"}
)
# Ces deux-là ont leur méthode dédiée, qui contrôle l'adresse visée.
RESERVED_PATHS = frozenset({"/loadix/turnstile"})
# Segments simples seulement : ni schéma, ni requête, ni fragment, ni encodage.
_ENDPOINT = re.compile(r"(/[A-Za-z0-9_-][A-Za-z0-9._-]*)+")
_CODE = re.compile(r"[a-z0-9_]{1,64}")


def check_addon_endpoint(endpoint: str) -> str:
    """Un chemin d'addon relatif au service. Lève ``SolverError``."""
    if not _ENDPOINT.fullmatch(endpoint) or ".." in endpoint:
        raise SolverError("endpoint_refuse")
    if endpoint.split("/")[1].lower() in RESERVED_ENDPOINTS or endpoint.lower() in RESERVED_PATHS:
        raise SolverError("endpoint_reserve")
    return endpoint


class TurnsolverClient:
    """Client HTTP vers le service turnsolver."""

    def __init__(self, base_url: str, *, timeout_ms: int = 60000, concurrency: int = 2) -> None:
        base = base_url.rstrip("/")
        # Une adresse héritée de FlareSolverr finit par « /v1 ».
        if base.endswith("/v1"):
            base = base[: -len("/v1")]
        parts = urlsplit(base)
        self.base_url = base
        self.host = parts.hostname or ""
        self.port = parts.port or (443 if parts.scheme == "https" else 80)
        self.timeout_ms = timeout_ms
        self.concurrency = max(1, concurrency)
        self.http = SafeHttp(
            HostPolicy((self.host,), frozenset({self.host})),
            DomainLimiter(self.concurrency + 1),  # un contrôle passe pendant un rendu
            timeout=MAX_CALL_SECONDS,
            max_attempts=1,
        )

    async def close(self) -> None:
        await self.http.close()

    # -- transport --------------------------------------------------------

    async def _send(
        self, method: str, path: str, payload: dict | None, timeout: float, max_bytes: int
    ) -> tuple[int, Any]:
        """(statut, corps JSON). Un corps illisible sur une erreur vaut ``None``."""
        try:
            with unobserved():
                response: Fetched = await asyncio.wait_for(
                    self.http.request(
                        method,
                        f"{self.base_url}{path}",
                        json_body=payload,
                        max_bytes=max_bytes,
                        follow_redirects=False,
                    ),
                    min(timeout, MAX_CALL_SECONDS),
                )
        except TimeoutError:
            raise SolverError("service_sans_reponse") from None
        except ResponseTooLarge:
            raise SolverError("reponse_trop_volumineuse") from None
        except FetchError as exc:
            reason = "service_sans_reponse" if "Timeout" in str(exc) else "service_injoignable"
            raise SolverError(reason) from None
        except (BlockedDestination, OSError):
            raise SolverError("service_injoignable") from None
        try:
            return response.status, response.json()
        except ValueError:
            if response.status == 200:
                raise SolverError("reponse_illisible", response.status) from None
            return response.status, None  # le statut suffit

    async def _object(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        timeout: float = CONTROL_SECONDS,
        max_bytes: int = MAX_ANSWER,
    ) -> dict:
        """Une réponse 200 portant un objet JSON ; sinon ``SolverError``."""
        status, data = await self._send(method, path, payload, timeout, max_bytes)
        if status == 404:
            raise SolverError("endpoint_inconnu", status)
        if status != 200:
            code = data.get("code") if isinstance(data, dict) else None
            if not isinstance(code, str) or not _CODE.fullmatch(code):
                code = "service_en_erreur"
            raise SolverError(code, status)
        if not isinstance(data, dict):
            raise SolverError("contrat_non_respecte", status)
        return data

    # -- /v1 --------------------------------------------------------------

    async def _v1(self, payload: dict, timeout: float, max_bytes: int = MAX_ANSWER) -> dict:
        status, data = await self._send("POST", "/v1", payload, timeout, max_bytes)
        if isinstance(data, dict) and data.get("status") == "error":
            timed_out = "Timeout after" in str(data.get("message") or "")
            raise SolverError("delai_du_navigateur" if timed_out else "page_non_chargee", status)
        if status >= 400:
            raise SolverError("service_en_erreur", status)
        if status != 200 or not isinstance(data, dict) or data.get("status") != "ok":
            raise SolverError("contrat_non_respecte", status)
        return data

    async def request_get(self, url: str, **kwargs: Any) -> TurnsolverResponse:
        return await self._request("request.get", url, **kwargs)

    async def request_post(self, url: str, post_data: str, **kwargs: Any) -> TurnsolverResponse:
        return await self._request("request.post", url, post_data=post_data, **kwargs)

    async def _request(
        self,
        cmd: str,
        url: str,
        *,
        post_data: str | None = None,
        max_timeout_ms: int | None = None,
        grace: float = 5.0,
        session: str | None = None,
        session_ttl_minutes: int | None = None,
        cookies: list[dict] | None = None,
        proxy: str | None = None,
        wait_seconds: int = 0,
        force_browser: bool = False,
    ) -> TurnsolverResponse:
        budget = max_timeout_ms or self.timeout_ms
        payload: dict[str, Any] = {"cmd": cmd, "url": url, "maxTimeout": budget}
        optional = {
            "postData": post_data,
            "session": session,
            "session_ttl_minutes": session_ttl_minutes,
            "cookies": cookies,
            "proxy": {"url": proxy} if proxy else None,
            # turnsolver 0.2 ignore les deux champs suivants : il n'exécute la
            # page que s'il détecte un défi. Voir docs/TURNSOLVER.md.
            "waitInSeconds": wait_seconds or None,
            "forceBrowser": force_browser or None,
        }
        payload |= {name: value for name, value in optional.items() if value is not None}
        data = await self._v1(payload, budget / 1000 + grace, MAX_ENVELOPE)
        solution = data.get("solution")
        if not isinstance(solution, dict):
            raise SolverError("contrat_non_respecte", 200)
        final, html = solution.get("url"), solution.get("response")
        if not isinstance(final, str) or not isinstance(html, str):
            raise SolverError("contrat_non_respecte", 200)
        seen = solution.get("status")
        headers = solution.get("headers")
        received = solution.get("cookies")
        return TurnsolverResponse(
            url=final,
            status=seen if type(seen) is int and 100 <= seen <= 599 else None,
            headers=(
                {str(k).lower(): str(v) for k, v in headers.items()}
                if isinstance(headers, dict)
                else {}
            ),
            html=html,
            cookies=[c for c in received if isinstance(c, dict)]
            if isinstance(received, list)
            else [],
            user_agent=str(solution.get("userAgent") or ""),
            challenge_solved=str(data.get("message") or "").lower().startswith("challenge solved"),
        )

    # -- sessions ---------------------------------------------------------

    async def session_create(self, session_id: str, ttl_minutes: int | None = None) -> str:
        payload: dict[str, Any] = {"cmd": "sessions.create", "session": session_id}
        if ttl_minutes is not None:
            payload["session_ttl_minutes"] = ttl_minutes
        created = (await self._v1(payload, CONTROL_SECONDS)).get("session")
        if not isinstance(created, str):
            raise SolverError("contrat_non_respecte", 200)
        return created

    async def session_destroy(self, session_id: str) -> None:
        await self._v1({"cmd": "sessions.destroy", "session": session_id}, CONTROL_SECONDS)

    async def sessions_list(self) -> list[str]:
        sessions = (await self._v1({"cmd": "sessions.list"}, CONTROL_SECONDS)).get("sessions")
        if not isinstance(sessions, list):
            raise SolverError("contrat_non_respecte", 200)
        return [str(s) for s in sessions]

    # -- addons -----------------------------------------------------------

    async def resolve_link(self, url: str, *, disable_cache: bool = False) -> ResolvedLink:
        """``/resolve`` (addon dlprotect). Le service répond 200 même en échec."""
        data = await self._object(
            "POST",
            "/resolve",
            {"url": url, "disable_cache": disable_cache},
            timeout=RESOLVE_SECONDS,
        )
        if error := data.get("error"):
            text = str(error).lower()
            if text.startswith("timeout"):
                reason = "timeout"
            elif text == "not a dl-protect link":
                reason = "not_dlprotect"
            else:
                reason = "resolution_failed"
            return ResolvedLink(url, error=reason)
        resolved = data.get("resolved_url")
        if not isinstance(resolved, str) or not _web_url(resolved):
            raise SolverError("contrat_non_respecte", 200)
        source = data.get("cache_source")
        return ResolvedLink(
            resolved,
            cached=data.get("cached") is True,
            cache_source=source if source in ("local", "remote") else None,
        )

    async def turnstile_token(
        self, site_url: str, *, site_key: str | None = None, action: str | None = None
    ) -> str:
        """Jeton Turnstile. turnsolver 0.2 n'a que ``/loadix/turnstile`` : il
        affiche le widget sur ``<site_url>/auth/login`` et lit la clé dans le
        code du site, ``site_key`` ne servant que de repli."""
        payload = {"site_url": site_url, "site_key": site_key, "action": action}
        data = await self._object(
            "POST",
            "/loadix/turnstile",
            {name: value for name, value in payload.items() if value is not None},
            timeout=TOKEN_SECONDS,
        )
        token = data.get("token")
        if not isinstance(token, str) or not token:
            raise SolverError("contrat_non_respecte", 200)
        return token

    async def loadix_login(self, credentials: dict) -> dict:
        """Les identifiants passent en mémoire ; ni stockés ni journalisés."""
        return await self._object("POST", "/loadix/login", credentials, timeout=LOGIN_SECONDS)

    async def addon_call(
        self,
        endpoint: str,
        payload: dict | None = None,
        *,
        method: str = "POST",
        timeout: float = 60.0,
    ) -> dict:
        """Point de passage générique vers un endpoint d'addon."""
        path = check_addon_endpoint(endpoint)
        method = method.upper()
        if method not in ("GET", "POST"):
            raise SolverError("methode_refusee")
        if method == "GET" and payload:
            if not all(isinstance(v, str | int | float) for v in payload.values()):
                raise SolverError("parametres_refuses")
            path, payload = f"{path}?{urlencode(payload)}", None
        return await self._object(method, path, payload, timeout=timeout)

    async def health(self) -> dict:
        data = await self._object("GET", "/health")
        if data.get("status") != "ok":
            raise SolverError("contrat_non_respecte", 200)
        return data

    async def negotiate_concurrency(self) -> int | None:
        try:
            announced = (await self.health()).get("max_browsers")
        except SolverError:
            return None
        if type(announced) is not int or announced < 1:
            return None
        self.concurrency = min(announced, 16)
        self.http.limiter = DomainLimiter(self.concurrency + 1)
        return self.concurrency


def _web_url(url: str) -> bool:
    if len(url) > MAX_URL:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname) and not parts.username
