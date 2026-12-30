"""Préqualification des fichiers par l'API officielle d'AllDebrid, pour le Download.

Seules ``POST /v4/link/redirector`` et ``POST /v4/link/infos`` sont appelées :
rien n'est débloqué, rien n'est envoyé à RDT Client. La clé est propre à ce
service ; aucune n'est lue dans RDT Client ni reprise du Stream.

Une réponse positive donne un constat de disponibilité, pas une permission. Les
liens « virtuels » rendus par AllDebrid restent dans le noyau : ils ne sont ni
écrits en base, ni journalisés, ni donnés aux plugins.

Le compte est partagé par toutes les instances : concurrence, cadence,
``Retry-After`` et refus du compte s'appliquent à lui.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ddl_bridge.integrations.debrid_hosts import OFFICIAL_APIS
from ddl_bridge.integrations.debrid_inspection import InspectionSession
from ddl_bridge.net.safety import host_matches
from ddl_bridge.resolve.pages import clean_url
from ddl_bridge.sdk.debrid import (
    DebridSource,
    Inspection,
    InspectionFile,
    InspectionIntent,
    InspectionState,
)
from ddl_bridge.stream.alldebrid import (
    ACCOUNT_ERRORS,
    ERROR_CODES,
    AllDebridClient,
    AllDebridError,
)

if TYPE_CHECKING:
    from ddl_bridge.config import Settings

log = logging.getLogger("ddl_bridge.inspection")

MAX_FILES = 32  # au-delà, la page désigne un lot : ambigu
NEGATIVE_SECONDS = 600.0  # refus définitif d'un lien
ACCOUNT_SECONDS = 600.0  # compte refusé : plus rien avant ce délai
DEFAULT_RETRY = 30.0
MAX_REMEMBERED = 5000
# Appels AllDebrid : 4 de front et environ 8 par seconde (limite officielle :
# 12 par seconde et 600 par minute, partagée avec le Stream).
CONCURRENCY = 4
INTERVAL = 0.12

# Diagnostic du client AllDebrid → état du SDK.
STATES: dict[str, InspectionState] = {
    "hebergeur_non_pris_en_charge": "unsupported_host",
    "redirecteur_non_pris_en_charge": "unsupported_host",
    "fichier_introuvable": "not_found",
    "lien_protege": "denied",
    "destination_refusee": "denied",
    "limite_api": "rate_limited",
    "reponse_invalide": "invalid_response",
    "delai_depasse": "timeout",
}
# Seuls ces constats peuvent changer d'eux-mêmes : le bilan d'une recherche est
# alors partiel, jamais vide.
TRANSIENT_STATES = frozenset(
    {
        "disabled",
        "unavailable",
        "authentication_required",
        "human_verification",
        "rate_limited",
        "timeout",
        "invalid_response",
        "expired",
        "budget_exhausted",
    }
)

# Le profil de l'opération en cours autorise-t-il la préqualification ?
_PROFILE_ALLOWS: ContextVar[bool] = ContextVar("inspection_profile", default=True)


@contextmanager
def profile_allows(allowed: bool) -> Iterator[None]:
    token = _PROFILE_ALLOWS.set(allowed)
    try:
        yield
    finally:
        _PROFILE_ALLOWS.reset(token)


def request_profile(allowed: bool) -> None:
    """Pour la suite d'une requête HTTP : chacune a sa tâche, donc son contexte."""
    _PROFILE_ALLOWS.set(allowed)


def allowed_by_profile() -> bool:
    return _PROFILE_ALLOWS.get()


@dataclass(frozen=True)
class PrivateLink:
    """Ce qui reste dans le noyau : le lien à remettre et l'hébergeur réel."""

    url: str
    host: str
    filename: str


@dataclass(frozen=True)
class Record:
    inspection: Inspection
    links: dict[str, PrivateLink] = field(default_factory=dict)
    until: float = 0.0  # horloge monotone


@dataclass
class _Flight:
    task: asyncio.Task[Record]
    waiters: int = 0


class DebridHub:
    """Le compte AllDebrid de préqualification, partagé par les instances."""

    def __init__(
        self,
        client: AllDebridClient,
        *,
        key: str,
        virtual_hosts: tuple[str, ...] = ("alldebrid.com",),
        hosters: Callable[[], tuple[str, ...]] = tuple,
        cache_seconds: float = 900.0,
        max_per_operation: int = 64,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self.configured = bool(key)
        # Change avec la clé : ce qui a été obtenu avec une autre ne sert plus.
        self.generation = hashlib.sha256(key.encode()).hexdigest()[:12] if key else "sans-cle"
        self.virtual_hosts = virtual_hosts
        self.hosters = hosters
        self.cache_seconds = cache_seconds
        self.max_per_operation = max(max_per_operation, CONCURRENCY)
        self.clock = clock
        self.closed = False
        self._limit = asyncio.Semaphore(CONCURRENCY)
        self._next_start = 0.0
        self._retry_until = 0.0
        self._blocked: tuple[str, float] | None = None
        self._records: dict[str, Record] = {}
        self._flights: dict[str, _Flight] = {}
        self.calls: Counter[str] = Counter()  # redirector, infos
        self.states: Counter[str] = Counter()
        self.shared = 0  # consultations regroupées ou déjà connues

    async def close(self) -> None:
        self.closed = True
        tasks = [flight.task for flight in self._flights.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._records.clear()
        await self.client.close()

    def status(self) -> dict[str, Any]:
        """Pour la console : des compteurs et des états, aucune adresse."""
        now = self.clock()
        blocked = self._blocked if self._blocked and self._blocked[1] > now else None
        return {
            "configured": self.configured,
            "state": "cle_absente"
            if not self.configured
            else blocked[0]
            if blocked
            else "limite_api"
            if self._retry_until > now
            else "pret",
            "retry_in_seconds": int(max(0.0, self._retry_until - now)),
            "calls": dict(self.calls),
            "results": dict(self.states),
            "reused": self.shared,
            "remembered": len(self._records),
        }

    def allows_standard(self, host: str) -> bool:
        return any(host_matches(host, domain) for domain in self.hosters())

    async def lookup(self, scope: str, source: DebridSource, *, reuse: bool = True) -> Record:
        """``scope`` cloisonne les constats par instance et configuration."""
        if not self.configured:
            return Record(Inspection(state="disabled"))
        if blocked := self._refusal():
            return Record(blocked)
        key = hashlib.sha256(f"{scope}\x1f{source.kind}\x1f{source.url}".encode()).hexdigest()
        if reuse:
            known = self._records.get(key)
            if known is not None and known.until > self.clock():
                self.shared += 1
                return known
        flight = self._flights.get(key)
        if flight is None:
            flight = self._flights[key] = _Flight(asyncio.create_task(self._ask(source)))
        else:
            self.shared += 1
        flight.waiters += 1
        try:
            record = await asyncio.shield(flight.task)
        finally:
            flight.waiters -= 1
            if not flight.waiters:
                if self._flights.get(key) is flight:
                    del self._flights[key]
                if not flight.task.done():
                    flight.task.cancel()
                    await asyncio.gather(flight.task, return_exceptions=True)
        if record.until > self.clock():
            if len(self._records) >= MAX_REMEMBERED:
                self._records.clear()
            self._records[key] = record
        return record

    def _refusal(self) -> Inspection | None:
        now = self.clock()
        if self._blocked and self._blocked[1] > now:
            return Inspection(state="authentication_required")
        if self._retry_until > now:
            return Inspection(
                state="rate_limited", retry_after=min(self._retry_until - now, 86400.0)
            )
        return None

    async def _paced(self) -> None:
        now = self.clock()
        start = max(now, self._next_start)
        self._next_start = start + INTERVAL
        if start > now:
            await asyncio.sleep(start - now)

    async def _ask(self, source: DebridSource) -> Record:
        async with self._limit:
            try:
                record = await self._inspect(source)
            except AllDebridError as exc:
                record = self._failed(exc)
            except Exception as exc:  # jamais le texte : il peut contenir l'adresse
                log.warning("préqualification : %s", type(exc).__name__)
                record = Record(Inspection(state="unavailable"))
        self.states[record.inspection.state] += 1
        return record

    def _failed(self, error: AllDebridError) -> Record:
        if error.code in ACCOUNT_ERRORS:
            if not self._blocked or self._blocked[0] != error.code:
                log.warning("compte AllDebrid de préqualification : %s", error.code)
            self._blocked = (error.code, self.clock() + ACCOUNT_SECONDS)
            return Record(Inspection(state="authentication_required"))
        if error.code == "limite_api":
            delay = min(error.retry_after or DEFAULT_RETRY, 86400.0)
            self._retry_until = max(self._retry_until, self.clock() + delay)
            return Record(Inspection(state="rate_limited", retry_after=delay))
        state = STATES.get(error.code, "unavailable")
        return self._negative(state)

    def _negative(self, state: InspectionState) -> Record:
        definitive = state not in TRANSIENT_STATES
        until = self.clock() + NEGATIVE_SECONDS if definitive else 0.0
        return Record(Inspection(state=state), until=until)

    async def _extract(self, url: str) -> list[str]:
        await self._paced()
        if self.closed:
            raise AllDebridError("erreur_reseau")
        self.calls["redirector"] += 1
        data = await self.client.redirector(url)
        links = data.get("links")
        if not isinstance(links, list) or not all(isinstance(link, str) for link in links):
            raise AllDebridError("reponse_invalide")
        for link in links:
            parts = urlsplit(link)
            host = (parts.hostname or "").lower()
            if (
                not clean_url(link)
                or parts.username
                or not any(host_matches(host, known) for known in self.virtual_hosts)
            ):
                # Un lien virtuel vient du débrideur : rien d'autre n'est remis.
                raise AllDebridError("reponse_invalide")
        return links

    async def _inspect(self, source: DebridSource) -> Record:
        links = [source.url]
        if source.kind == "redirector":
            links = list(dict.fromkeys(await self._extract(source.url)))
            if not links:
                return self._negative("not_found")
            if len(links) > MAX_FILES:
                return self._negative("ambiguous")
        await self._paced()
        self.calls["infos"] += 1
        data = await self.client.infos(links)
        infos = data.get("infos")
        if not isinstance(infos, list):
            raise AllDebridError("reponse_invalide")
        asked = set(links)
        files: list[InspectionFile] = []
        private: dict[str, PrivateLink] = {}
        refusals: list[AllDebridError] = []
        for info in infos:
            if not isinstance(info, dict) or info.get("link") not in asked:
                raise AllDebridError("reponse_invalide")
            if error := info.get("error"):
                code = error.get("code") if isinstance(error, dict) else None
                refusals.append(AllDebridError(_code(code)))
                continue
            link, name, size = info["link"], info.get("filename"), info.get("size")
            host = info.get("hostDomain") or info.get("host")
            if not isinstance(name, str) or not isinstance(host, str) or not host:
                raise AllDebridError("reponse_invalide")
            ident = hashlib.sha256(link.encode()).hexdigest()[:32]
            try:
                found = InspectionFile(
                    opaque_id=ident,
                    filename=name,
                    size=size if type(size) is int and size > 0 else None,
                    available=True,
                )
            except ValueError:
                raise AllDebridError("reponse_invalide") from None
            if ident not in private:
                files.append(found)
                private[ident] = PrivateLink(link, _domain(host), name)
        if not files:
            if refusals:
                return self._failed(refusals[0])
            return self._negative("not_found")
        ttl = self.cache_seconds
        inspection = Inspection(
            state="ready", files=tuple(files), expires_at=int(time.time() + ttl) + 1
        )
        return Record(inspection, private, self.clock() + ttl)


def _code(upstream: object) -> str:
    return ERROR_CODES.get(upstream if isinstance(upstream, str) else "", "erreur_alldebrid")


def _domain(host: str) -> str:
    """``hostDomain`` est un domaine ; un nom court (``host``) devient ``nom.com``."""
    host = host.strip().lower().rstrip(".")
    return host if "." in host else f"{host}.com"


def hub_from(settings: Settings, hosters: Callable[[], tuple[str, ...]]) -> DebridHub | None:
    """Le service tel que la configuration le décrit ; None s'il est désactivé."""
    if not settings.debrid_inspection_enabled:
        return None
    virtual: tuple[str, ...] = ("alldebrid.com",)
    if settings.alldebrid_api_url != OFFICIAL_APIS["alldebrid"]:
        # Recette : les liens virtuels du faux service.
        virtual += (urlsplit(settings.alldebrid_api_url).hostname or "",)
    key = settings.debrid_inspection_alldebrid_api_key
    return DebridHub(
        AllDebridClient(settings.alldebrid_api_url, key),
        key=key,
        virtual_hosts=virtual,
        hosters=hosters,
        cache_seconds=settings.debrid_inspection_cache_seconds,
        max_per_operation=settings.debrid_inspection_max_per_search,
    )


class CountingSession(InspectionSession):
    """La portée d'une opération, avec le décompte des constats rendus au plugin."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.seen: Counter[str] = Counter()
        self.retry_after: float | None = None

    async def inspect(self, source: DebridSource, *, intent: InspectionIntent) -> Inspection:
        result = await super().inspect(source, intent=intent)
        self.seen[result.state] += 1
        if result.retry_after is not None:
            self.retry_after = max(self.retry_after or 0.0, result.retry_after)
        return result

    def incomplete(self) -> bool:
        """Quelque chose n'a pas pu être vérifié et pourrait l'être plus tard."""
        return any(state in TRANSIENT_STATES for state in self.seen)
