"""Client HTTP sortant : destinations vérifiées, lecture bornée, redirections
contrôlées, limites par domaine, Retry-After et reprises limitées.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import zlib
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpcore
import httpx

from ddl_bridge import __version__
from ddl_bridge.net.safety import BlockedDestination, GuardedBackend, HostPolicy, origin

log = logging.getLogger("ddl_bridge.net.http")

USER_AGENT = f"ddl-bridge/{__version__}"
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_SAFE_CROSS_ORIGIN = frozenset(
    {"accept", "accept-encoding", "accept-language", "user-agent", "range"}
)


class FetchError(Exception):
    """Échec réseau ; message sans URL ni secret."""


class TooManyRedirects(FetchError):
    pass


class RateLimited(FetchError):
    def __init__(self, retry_after: float) -> None:
        super().__init__("limite de débit du site")
        self.retry_after = retry_after


class ResponseTooLarge(FetchError):
    pass


@dataclass
class Fetched:
    status: int
    url: str
    headers: httpx.Headers
    body: bytes
    truncated: bool = False
    http_version: str | None = None  # protocole de la réponse, non celui demandé
    anonymous_get: bool = False  # ni cookie, secret ou en-tête propre, redirections comprises

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    def text(self) -> str:
        return self.body.decode(self._charset(), errors="replace")

    def _charset(self) -> str:
        for part in self.headers.get("content-type", "").split(";")[1:]:
            key, _, value = part.strip().partition("=")
            if key.lower() == "charset" and value:
                try:
                    "".encode(value.strip('"'))
                    return value.strip('"')
                except LookupError:
                    break
        return "utf-8"

    def json(self) -> Any:
        return json.loads(self.body)


@dataclass(frozen=True)
class Exchange:
    """Ce qu'un appel a obtenu, sans URL ni contenu."""

    status: int
    retry_after: float | None = None


_observed: ContextVar[list[Exchange] | None] = ContextVar("ddl_http_exchanges", default=None)
MAX_OBSERVED = 32


class QueueClock:
    """Temps passé à attendre le quota d'un domaine : il n'est pas imputé à la
    source. Il ne compte que si aucune de ses requêtes n'est en cours, car une
    source qui attend derrière elle-même est lente, pas lésée. La valeur est
    lisible pendant l'attente."""

    def __init__(self) -> None:
        self._total = 0.0
        self._waiting = 0
        self._running = 0
        self._since: float | None = None  # début de l'attente en cours

    def _change(self, waiting: int = 0, running: int = 0) -> None:
        now = time.monotonic()
        if self._since is not None:
            self._total += now - self._since
        self._waiting += waiting
        self._running += running
        self._since = now if self._waiting and not self._running else None

    def enter(self) -> None:
        self._change(waiting=1)

    def leave(self) -> None:
        self._change(waiting=-1)

    def start(self) -> None:
        self._change(running=1)

    def stop(self) -> None:
        self._change(running=-1)

    def add(self, seconds: float) -> None:
        self._total += seconds

    def seconds(self) -> float:
        current = 0.0 if self._since is None else time.monotonic() - self._since
        return self._total + current


queued_time: ContextVar[QueueClock | None] = ContextVar("ddl_http_queued", default=None)


@contextmanager
def observe() -> Iterator[list[Exchange]]:
    """Relève les statuts reçus pendant un appel à une source, pour distinguer
    une panne d'une réponse vide. Propre à la tâche asyncio en cours.
    """
    seen: list[Exchange] = []
    token = _observed.set(seen)
    try:
        yield seen
    finally:
        _observed.reset(token)


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    from email.utils import parsedate_to_datetime

    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


MAX_IDLE_HOSTS = 512  # au-delà, les domaines au repos sont oubliés


class DomainLimiter:
    """État partagé entre tous les clients : concurrence et pauses par domaine."""

    def __init__(self, concurrency: int = 2) -> None:
        self.concurrency = concurrency
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._cooldown: dict[str, float] = {}

    def semaphore(self, host: str) -> asyncio.Semaphore:
        """À acquérir sans rendre la main entre les deux : un sémaphore au repos
        peut être remplacé."""
        found = self._semaphores.get(host)
        if found is None:
            if len(self._semaphores) >= MAX_IDLE_HOSTS:
                self._forget_idle()
            found = self._semaphores[host] = asyncio.Semaphore(self.concurrency)
        return found

    def _forget_idle(self) -> None:
        now = time.monotonic()
        self._cooldown = {h: until for h, until in self._cooldown.items() if until > now}
        for host, semaphore in list(self._semaphores.items()):
            # ``_value`` au maximum : personne ne le détient, donc personne n'attend.
            if semaphore._value == self.concurrency and not semaphore.locked():
                del self._semaphores[host]

    def check(self, host: str) -> None:
        remaining = self._cooldown.get(host, 0) - time.monotonic()
        if remaining > 0:
            raise RateLimited(remaining)

    def pause(self, host: str, seconds: float) -> None:
        self._cooldown[host] = time.monotonic() + min(seconds, 3600)


class SafeHttp:
    """Une instance par intégration : ses propres cookies et sa propre politique."""

    def __init__(
        self,
        policy: HostPolicy,
        limiter: DomainLimiter | None = None,
        *,
        timeout: float = 10.0,
        max_redirects: int = 5,
        max_attempts: int = 2,
        allow_http2: bool = False,
        provider_id: str | None = None,
        allowed_origin: tuple[str, str, int | None] | None = None,
    ) -> None:
        self.policy = policy
        self.allowed_origin = allowed_origin
        self._sessions: list[SafeHttp] = []
        self._timeout = timeout
        self.limiter = limiter or DomainLimiter()
        self.max_redirects = max_redirects
        self.max_attempts = max_attempts
        self.allow_http2 = allow_http2
        self.provider_id = provider_id
        self.last_response: dict[str, str | int | bool] | None = None
        transport = httpx.AsyncHTTPTransport(trust_env=False, http1=True, http2=allow_http2)
        # Remplace le pool pour brancher la résolution vérifiée. La version
        # de httpx est bornée et un test vérifie que le garde-fou s'applique.
        transport._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            network_backend=GuardedBackend(policy),
            http1=True,
            http2=allow_http2,
            max_connections=20,
            keepalive_expiry=5.0,
        )
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            # Pas de compression : la limite de taille porte sur ce qui est reçu.
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
        )

    async def close(self) -> None:
        for session in self._sessions:
            await session.close()
        self._sessions.clear()
        await self._client.aclose()

    def session_for_origin(self, url: str) -> SafeHttp:
        """New isolated cookie jar locked to one official origin (one per account)."""
        self.policy.check_url(url)
        if self.allowed_origin is not None:
            raise ValueError("session already scoped")
        session = SafeHttp(
            self.policy,
            self.limiter,
            timeout=self._timeout,
            max_redirects=self.max_redirects,
            max_attempts=self.max_attempts,
            allow_http2=self.allow_http2,
            provider_id=self.provider_id,
            allowed_origin=origin(url),
        )
        self._sessions.append(session)
        return session

    def clear_cookies(self) -> None:
        self._client.cookies.clear()

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        data: Any = None,
        content: bytes | None = None,
        max_bytes: int = 2 * 1024 * 1024,
        truncate: bool = False,
        follow_redirects: bool = True,
    ) -> Fetched:
        """``truncate=True`` coupe la lecture à ``max_bytes`` (sondes) ; sinon
        un dépassement est une erreur. Rien n'est écrit sur disque.
        """
        current = url
        current_headers = dict(headers or {})
        visited: set[str] = set()
        anonymous = True  # sur toute la chaîne, pas seulement le dernier saut
        for _hop in range(self.max_redirects + 1):
            result = await self._attempts(
                method, current, current_headers, json_body, data, content, max_bytes, truncate
            )
            anonymous = anonymous and result.anonymous_get
            result.anonymous_get = anonymous
            if not follow_redirects or result.status not in _REDIRECTS:
                return result
            location = result.headers.get("location")
            if not location:
                return result
            visited.add(current)
            target = urljoin(current, location)
            if target in visited:
                raise TooManyRedirects("boucle de redirection")
            if origin(target) != origin(current):
                current_headers = {
                    k: v for k, v in current_headers.items() if k.lower() in _SAFE_CROSS_ORIGIN
                }
                if json_body is not None or data is not None or content is not None:
                    raise BlockedDestination("redirection d'une écriture vers un autre site")
            if result.status == 303 or (result.status in (301, 302) and method == "POST"):
                method, json_body, data, content = "GET", None, None, None
            current = target
        raise TooManyRedirects("trop de redirections")

    @asynccontextmanager
    async def stream(
        self, url: str, *, headers: Mapping[str, str] | None = None
    ) -> AsyncIterator[httpx.Response]:
        """Lecture progressive d'une réponse, avec les mêmes contrôles de
        destination à chaque redirection. Le corps n'est pas lu d'avance."""
        current, sent = url, dict(headers or {})
        for _hop in range(self.max_redirects + 1):
            host = self.policy.check_url(current)
            self.limiter.check(host)
            request = self._client.build_request("GET", current, headers=sent)
            try:
                response = await self._client.send(request, stream=True)
            except (httpx.HTTPError, httpcore.ConnectError, OSError) as exc:
                raise FetchError(f"erreur réseau ({type(exc).__name__})") from None
            location = response.headers.get("location")
            if response.status_code in _REDIRECTS and location:
                await response.aclose()
                target = urljoin(current, location)
                if origin(target) != origin(current):
                    sent = {k: v for k, v in sent.items() if k.lower() in _SAFE_CROSS_ORIGIN}
                current = target
                continue
            try:
                yield response
            finally:
                await response.aclose()
            return
        raise TooManyRedirects("trop de redirections")

    async def get(self, url: str, **kwargs: Any) -> Fetched:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> Fetched:
        return await self.request("POST", url, **kwargs)

    async def _attempts(
        self, method, url, headers, json_body, data, content, max_bytes, truncate
    ) -> Fetched:
        host = self.policy.check_url(url)
        if self.allowed_origin is not None and origin(url) != self.allowed_origin:
            raise BlockedDestination("origine de session interdite")
        idempotent = method in ("GET", "HEAD", "PROPFIND")
        attempts = self.max_attempts if idempotent else 1
        for attempt in range(1, attempts + 1):
            self.limiter.check(host)
            try:
                semaphore = self.limiter.semaphore(host)
                clock = queued_time.get()
                if clock is not None:
                    clock.enter()
                try:
                    await semaphore.acquire()
                    if clock is not None:
                        clock.start()
                finally:  # une attente interrompue compte aussi
                    if clock is not None:
                        clock.leave()
                try:
                    result = await self._once(
                        method, url, headers, json_body, data, content, max_bytes, truncate
                    )
                finally:
                    if clock is not None:
                        clock.stop()
                    semaphore.release()
            except (httpx.HTTPError, httpcore.ConnectError, OSError) as exc:
                if attempt >= attempts:
                    raise FetchError(f"erreur réseau ({type(exc).__name__})") from exc
                await asyncio.sleep(_backoff(attempt))
                continue
            if result.status in (429, 503):
                retry_after = parse_retry_after(result.headers.get("retry-after"))
                if result.status == 429 or retry_after is not None:
                    self.limiter.pause(host, retry_after if retry_after is not None else 30.0)
            if result.status == 429:
                return result
            if result.status in (502, 503, 504) and attempt < attempts:
                if parse_retry_after(result.headers.get("retry-after")) is None:
                    await asyncio.sleep(_backoff(attempt))
                    continue
            return result
        raise FetchError("tentatives épuisées")  # pragma: no cover

    async def _once(
        self, method, url, headers, json_body, data, content, max_bytes, truncate
    ) -> Fetched:
        request = self._client.build_request(
            method, url, headers=headers, json=json_body, data=data, content=content
        )
        started = time.monotonic()
        response = await self._client.send(request, stream=True)
        if (seen := _observed.get()) is not None and len(seen) < MAX_OBSERVED:
            retry_after = parse_retry_after(response.headers.get("retry-after"))
            seen.append(Exchange(response.status_code, retry_after))
        try:
            body, truncated = bytearray(), False
            if method != "HEAD":
                body, truncated = await _read(response, max_bytes, truncate)
            return Fetched(
                response.status_code,
                url,
                response.headers,
                bytes(body),
                truncated,
                http_version=response.http_version,
                anonymous_get=(
                    method == "GET"
                    and set(request.headers)
                    <= {
                        "host",
                        "connection",
                        "accept",
                        "accept-encoding",
                        "user-agent",
                        "accept-language",
                        "range",
                    }
                ),
            )
        finally:
            await response.aclose()
            if self.provider_id is not None:
                # Rien d'autre que les champs synthétiques : pas de chemin, de
                # query string, d'en-têtes ni de valeur provenant du corps.
                info: dict[str, str | int | bool] = {
                    "host": request.url.host,
                    "status": response.status_code,
                    "http_version": response.http_version,
                    "http2_requested": self.allow_http2,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                }
                self.last_response = info
                log.debug(
                    "provider=%s host=%s status=%d http_version=%s "
                    "http2_requested=%s duration_ms=%d",
                    self.provider_id,
                    info["host"],
                    info["status"],
                    info["http_version"],
                    info["http2_requested"],
                    info["duration_ms"],
                )


async def _read(response: httpx.Response, max_bytes: int, truncate: bool) -> tuple[bytearray, bool]:
    """Lecture bornée. Un serveur qui compresse malgré tout n'a droit qu'à une
    couche gzip ou deflate, décompressée sans jamais dépasser la limite.
    """
    encoding = response.headers.get("content-encoding", "").strip().lower()
    if encoding not in ("", "identity", "gzip", "deflate"):
        raise FetchError("encodage de réponse non pris en charge")
    inflate = zlib.decompressobj(47) if encoding in ("gzip", "deflate") else None
    body, received = bytearray(), 0
    async for chunk in response.aiter_raw():
        received += len(chunk)
        if inflate is not None:
            if received > 2 * max_bytes + 65536:
                raise ResponseTooLarge("réponse trop volumineuse")
            try:
                chunk = inflate.decompress(chunk, max_bytes + 1 - len(body))
            except zlib.error as exc:
                raise FetchError("réponse compressée invalide") from exc
        body.extend(chunk)
        if len(body) > max_bytes or (truncate and len(body) >= max_bytes):
            if not truncate:
                raise ResponseTooLarge("réponse trop volumineuse")
            del body[max_bytes:]
            return body, True
    return body, False


def _backoff(attempt: int) -> float:
    return min(2.0, 0.25 * 2**attempt) + random.random() * 0.25  # noqa: S311
