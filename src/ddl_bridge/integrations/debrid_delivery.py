"""Remettre à un lecteur l'adresse temporaire d'un lien d'hébergeur.

Une recherche ne débloque rien : elle demande seulement si l'hébergeur est pris
en charge. Le déblocage, par l'API officielle, a lieu pour le fichier que le
lecteur ouvre, une fois, quel que soit le nombre de demandes simultanées. Le
bridge ne lit que les métadonnées (un seul octet demandé) et ne transporte
jamais le fichier. Rien ici ne parle à RDT.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlsplit

from ddl_bridge.integrations.alldebrid import AllDebridError
from ddl_bridge.integrations.debrid_account import DebridAccount
from ddl_bridge.integrations.debrid_hosts import DiscoveryError, HosterList, PublicHosterLists
from ddl_bridge.net.http import DomainLimiter, FetchError, RateLimited, SafeHttp
from ddl_bridge.net.safety import BlockedDestination, HostPolicy, host_matches
from ddl_bridge.resolve.hosts import hostname
from ddl_bridge.resolve.media import magic_is_video

log = logging.getLogger("ddl_bridge.stream")

MEDIA_NAME = re.compile(r"\.(mkv|mp4|m4v|avi|webm|mov|ts|m2ts|m3u8)$", re.IGNORECASE)
ARCHIVE_NAME = re.compile(r"\.(rar|r\d\d|zip|7z|tar|gz|iso|img|\d{3})$", re.IGNORECASE)
_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")
DELAY_POLL = 5.0  # intervalle minimal documenté
PENDING_TTL = 3600.0
MAX_REMEMBERED = 500
MAX_FLIGHTS = 32  # déblocages simultanés de fichiers différents
MAX_PENDING = 128
STALE_PERIODS = 3  # relevés manqués avant qu'une liste ne vaille plus rien


class StreamError(Exception):
    """``code`` : diagnostic lisible, sans lien ni clé."""

    def __init__(self, code: str, retry_after: float | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after


@dataclass(frozen=True)
class Unlocked:
    url: str  # adresse temporaire et signée : jamais journalisée
    filename: str
    size: int | None
    content_type: str
    expires_at: float  # fin de réutilisation (horloge monotone)


@dataclass
class _Pending:
    ident: str
    filename: str
    size: int | None
    created: float
    asked: float | None = None  # dernière question à « delayed »


@dataclass(frozen=True)
class Probe:
    status: int
    content_type: str
    size: int | None


async def probe_source(http: SafeHttp, url: str) -> Probe:
    """Un seul octet demandé : type et taille, rien de plus."""
    try:
        response = await http.get(
            url, headers={"Range": "bytes=0-0"}, max_bytes=1024, truncate=True
        )
    except RateLimited as exc:
        raise StreamError("limite_hebergeur", exc.retry_after) from None
    except FetchError:
        raise StreamError("erreur_reseau") from None
    except BlockedDestination:
        raise StreamError("destination_refusee") from None
    size = None
    if response.status == 206:
        match = _CONTENT_RANGE.fullmatch(response.headers.get("content-range", "").strip())
        if match and (match[1], match[2]) == ("0", "0"):
            size = int(match[3])
    else:
        length = response.headers.get("content-length", "")
        size = int(length) if length.isdigit() else None
    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
    return Probe(response.status, content_type, size)


async def sniffs_video(http: SafeHttp, url: str) -> bool:
    """Le type annoncé ne dit rien : un seul kilo-octet lu, pour la signature."""
    try:
        response = await http.get(
            url, headers={"Range": "bytes=0-1023"}, max_bytes=1024, truncate=True
        )
    except RateLimited as exc:
        raise StreamError("limite_hebergeur", exc.retry_after) from None
    except FetchError:
        raise StreamError("erreur_reseau") from None
    except BlockedDestination:
        raise StreamError("destination_refusee") from None
    return response.status in (200, 206) and magic_is_video(response.body)


@dataclass
class _Flight:
    task: asyncio.Task[Unlocked]
    waiters: int = 0


def _link_key(link: str) -> str:
    return hashlib.sha256(link.encode()).hexdigest()


def _integer(value: object) -> int | None:
    return value if type(value) is int and value > 0 else None


class DebridDelivery:
    def __init__(
        self,
        account: DebridAccount,
        public: PublicHosterLists,
        *,
        private_hosts: frozenset[str] = frozenset(),
        reuse_seconds: float = 600.0,
        delayed_wait: float = 40.0,
        hosts_ttl: float = 3600.0,
        status_ttl: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.on_change = on_change
        self.account = account
        self.client = account.client
        self.public = public
        self.reuse_seconds = reuse_seconds
        self.delayed_wait = delayed_wait
        self.hosts_ttl = hosts_ttl
        self.status_ttl = status_ttl
        self.clock = clock
        self.sleep = sleep
        self.http = SafeHttp(
            HostPolicy(None, private_hosts), DomainLimiter(8), timeout=15, max_attempts=1
        )
        self._listing = HosterList()
        self._listing_at: float | None = None
        self._quota: tuple[str, ...] = ()  # domaines au quota épuisé
        self._quota_at = 0.0
        self.max_flights = MAX_FLIGHTS
        self._next_refresh = 0.0
        self._refreshing: asyncio.Task | None = None
        self._ready: dict[str, Unlocked] = {}
        self._pending: dict[str, _Pending] = {}
        self._flights: dict[str, _Flight] = {}
        self.errors: Counter[str] = Counter()
        self.delays: deque[float] = deque(maxlen=50)
        self.unlocks = 0

    async def close(self) -> None:
        tasks: list[asyncio.Task] = [f.task for f in self._flights.values()]
        if self._refreshing is not None:
            tasks.append(self._refreshing)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.http.close()
        await self.public.close()

    # -- état du service --------------------------------------------------

    def _current(self) -> HosterList:
        """La liste publique, tant qu'elle a été relue assez récemment."""
        limit = STALE_PERIODS * max(self.hosts_ttl, self.status_ttl)
        if self._listing_at is None or self.clock() - self._listing_at > limit:
            return HosterList()
        return self._listing

    @property
    def domains(self) -> tuple[str, ...]:
        found = [d for hoster in self._current().hosters for d in hoster.domains]
        return tuple(dict.fromkeys(found))

    def unavailable(self) -> str:
        """Ce qui empêche tout déblocage en ce moment, sinon ""."""
        if code := self.account.blocked("stream"):
            return code
        if self.account.retry_in():
            return "limite_api"
        if not self._current().hosters:
            return "liste_hebergeurs_indisponible"
        return ""

    def eligible(self, url: str) -> str:
        """ "" si AllDebrid prend ce lien, sinon le motif. Sans appel réseau."""
        if reason := self.unavailable():
            return reason
        host = hostname(url)
        exhausted = self.clock() - self._quota_at <= STALE_PERIODS * self.status_ttl
        for hoster in self._current().hosters:
            if any(host_matches(host, d) for d in hoster.domains):
                if hoster.operational is False:
                    return "hebergeur_indisponible"
                if exhausted and any(host_matches(host, d) for d in self._quota):
                    return "quota_atteint"
                return ""
        return "hebergeur_non_pris_en_charge"

    async def ensure(self, wait: float = 5.0) -> None:
        task = self._refreshing
        if self.clock() >= self._next_refresh:
            if task is None or task.done():
                task = self._refreshing = asyncio.create_task(self._refresh())
        elif self._listing_at is not None:
            return
        # La première découverte est attendue par toutes les demandes.
        if task is not None and not task.done():
            await asyncio.wait({task}, timeout=wait)

    async def run_forever(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.ensure()
            except Exception as exc:  # la boucle ne doit pas mourir
                log.error("état AllDebrid : %s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), max(5.0, self._next_refresh - self.clock()))
            except TimeoutError:
                pass

    async def _refresh(self) -> None:
        now = self.clock()
        self._next_refresh = now + self.status_ttl
        if self._listing_at is None or now - self._listing_at >= self.hosts_ttl:
            try:
                before = self.domains
                self._listing = await self.public.fetch("alldebrid")
                self._listing_at = now
                if self.on_change is not None and self.domains != before:
                    self.on_change()
            except DiscoveryError as exc:
                self.errors["liste_hebergeurs_indisponible"] += 1
                log.warning("liste des hébergeurs AllDebrid : %s", exc.status)
                self._next_refresh = now + min(exc.retry_after or 60.0, 900.0)
        try:
            answer = await self._call(self.client.user)
            user = answer.get("user")
            if not isinstance(user, dict) or not isinstance(user.get("isPremium"), bool):
                raise AllDebridError("reponse_invalide")
            if not user["isPremium"]:
                raise AllDebridError("compte_non_premium")
            hosts = (await self._call(self.client.user_hosts)).get("hosts")
            self._quota, self._quota_at = _exhausted(hosts), self.clock()
        except AllDebridError as exc:
            self._account_failed(exc)

    def _account_failed(self, error: AllDebridError) -> None:
        self.account.failed(error, "stream")
        if not self.account.blocked("stream"):
            self._next_refresh = self.clock() + min(error.retry_after or 60.0, 900.0)

    async def _call(self, operation: Callable[..., Awaitable[dict[str, Any]]], *args: str) -> dict:
        """Un appel à l'API, par la porte du compte."""
        return await self.account.call("stream", operation, *args)

    # -- déblocage --------------------------------------------------------

    def known(self, link: str) -> Unlocked | None:
        found = self._ready.get(_link_key(link))
        return found if found and found.expires_at > self.clock() else None

    def invalidate(self, link: str, only: Unlocked | None = None) -> None:
        """``only`` : n'oublier que cette adresse-là, pas celle qui l'a remplacée."""
        key = _link_key(link)
        if only is None or self._ready.get(key) is only:
            self._ready.pop(key, None)

    async def revoked(self, found: Unlocked) -> bool:
        """L'adresse n'est plus servie. Une panne passagère ne le prouve pas."""
        try:
            return (await probe_source(self.http, found.url)).status in (401, 403, 404, 410)
        except StreamError:
            return False

    async def unlock(self, link: str, *, hoster: str | None = None) -> Unlocked:
        """``hoster`` : l'adresse qui dit l'hébergeur quand ``link`` est un lien
        virtuel du débrideur."""
        if found := self.known(link):
            return found
        key = _link_key(link)
        flight = self._flights.get(key)
        if flight is None or flight.task.done():
            if len(self._flights) >= self.max_flights:
                raise StreamError("service_occupe", DELAY_POLL)
            task = asyncio.create_task(self._unlock(key, link, hoster))
            flight = self._flights[key] = _Flight(task)
            task.add_done_callback(lambda t: self._landed(key, t))
        flight.waiters += 1
        try:
            return await asyncio.shield(flight.task)
        finally:
            flight.waiters -= 1

    def _abandoned(self, key: str) -> bool:
        """Plus personne n'attend : la préparation différée n'est plus suivie ;
        elle reste connue et sera reprise à la prochaine demande."""
        flight = self._flights.get(key)
        return flight is not None and not flight.waiters

    def _landed(self, key: str, task: asyncio.Task) -> None:
        flight = self._flights.get(key)
        if flight is not None and flight.task is task:
            del self._flights[key]
        if not task.cancelled():
            task.exception()  # lue par ceux qui attendent ; sinon sans suite

    async def _unlock(self, key: str, link: str, hoster: str | None = None) -> Unlocked:
        started = self.clock()
        try:
            await self.ensure()
            if delay := self.account.retry_in():
                raise StreamError("limite_api", delay)
            if reason := self.eligible(hoster or link):
                raise StreamError(reason)
            found = await self._resolve(key, link)
        except StreamError as exc:
            self.errors[exc.code] += 1
            raise
        except AllDebridError as exc:
            # Le compte a déjà retenu ce qui le vise ; un lien mort ne
            # déplace pas le prochain relevé.
            self.errors[exc.code] += 1
            raise StreamError(exc.code, exc.retry_after) from None
        self.unlocks += 1
        self.delays.append(round(self.clock() - started, 3))
        if len(self._ready) >= MAX_REMEMBERED:
            self._ready.clear()
        self._ready[key] = found
        return found

    async def _resolve(self, key: str, link: str) -> Unlocked:
        now = self.clock()
        self._pending = {k: p for k, p in self._pending.items() if now - p.created < PENDING_TTL}
        pending = self._pending.get(key)
        url = ""
        if pending is None:
            data = await self._call(self.client.unlock, link)
            name, size = _text(data.get("filename")), _number(data.get("filesize"))
            url, ident = _text(data.get("link")), _number(data.get("delayed"))
            if not url and ident:
                while len(self._pending) >= MAX_PENDING:
                    del self._pending[next(iter(self._pending))]
                pending = self._pending[key] = _Pending(str(ident), name, size, now)
            elif not url:
                raise StreamError("format_illisible" if data.get("streams") else "reponse_invalide")
        if pending is not None:
            url = await self._wait(key, pending)
            name, size = pending.filename, pending.size
        return await self._verify(url or "", name, size)

    async def _wait(self, key: str, pending: _Pending) -> str:
        """Préparation différée : au plus une question toutes les cinq secondes."""
        deadline = self.clock() + self.delayed_wait
        while True:
            early = 0.0 if pending.asked is None else pending.asked + DELAY_POLL - self.clock()
            if early > 0:  # une autre demande vient de poser la question
                if self.clock() + early > deadline or self._abandoned(key):
                    raise StreamError("preparation_en_cours", early)
                await self.sleep(early)
            pending.asked = self.clock()
            try:
                data = await self._call(self.client.delayed, pending.ident)
            except AllDebridError as exc:
                if exc.code == "lien_expire":
                    self._pending.pop(key, None)
                raise
            finally:  # l'appel a pu attendre son tour : l'écart part de la réponse
                pending.asked = self.clock()
            status, url = _number(data.get("status")), _text(data.get("link"))
            if status == 2 and url:
                self._pending.pop(key, None)
                return url
            if status == 3:
                self._pending.pop(key, None)
                raise StreamError("preparation_echouee")
            if status != 1:
                raise StreamError("reponse_invalide")
            left = _integer(data.get("time_left"))
            if self.clock() + DELAY_POLL > deadline or self._abandoned(key):
                raise StreamError("preparation_en_cours", float(max(left or 0, DELAY_POLL)))

    async def _verify(self, url: str, name: str, announced: int | None) -> Unlocked:
        if not name:
            name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
        if ARCHIVE_NAME.search(name):
            raise StreamError("format_illisible")
        found = await probe_source(self.http, url)
        if found.status in (404, 410):
            raise StreamError("fichier_introuvable")
        if found.status == 429:
            raise StreamError("limite_hebergeur")
        if found.status not in (200, 206):
            raise StreamError("lien_refuse")
        if found.content_type == "text/html":
            raise StreamError("reponse_html")
        video = found.content_type.startswith("video/") or "mpegurl" in found.content_type
        # L'extension seule ne prouve rien.
        if not video and not await sniffs_video(self.http, url):
            raise StreamError("format_illisible")
        if found.size is not None and announced is not None and found.size != announced:
            raise StreamError("taille_incoherente")
        return Unlocked(
            url,
            name,
            found.size or announced,
            found.content_type,
            self.clock() + self.reuse_seconds,
        )

    def status(self) -> dict:
        now = self.clock()
        return {
            "refusal": self.unavailable(),
            "hosters": len(self._listing.hosters),
            "quota_exhausted_domains": len(self._quota),
            "pending": len(self._pending),
            "ready": sum(u.expires_at > now for u in self._ready.values()),
            "unlocks": self.unlocks,
            "errors": dict(self.errors),
            "resolution_seconds": list(self.delays),
        }


def _text(value: object) -> str:
    """Un texte attendu : absent donne "", autre chose rend la réponse inutilisable."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise StreamError("reponse_invalide")
    return value


def _number(value: object) -> int | None:
    """Un entier attendu : ni texte, ni booléen ; zéro ou absent donne None."""
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise StreamError("reponse_invalide")
    return value or None


def _exhausted(hosts: object) -> tuple[str, ...]:
    if not isinstance(hosts, dict):
        return ()
    found: list[str] = []
    for entry in hosts.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("domains"), list):
            continue
        quota, limit = entry.get("quota"), entry.get("quotaMax")
        if type(quota) is int and type(limit) is int and limit > 0 and quota <= 0:
            found += [d for d in entry["domains"] if isinstance(d, str)]
    return tuple(found)
