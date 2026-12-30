"""Préqualification des fichiers par l'API officielle d'AllDebrid.

Seules ``POST /v4/link/redirector`` et ``POST /v4/link/infos`` sont appelées :
rien n'est débloqué, rien n'est envoyé à RDT Client. Aucune clé n'est lue dans
RDT Client.

Une réponse positive donne un constat de disponibilité, pas une permission. Les
liens « virtuels » rendus par AllDebrid restent dans le noyau : ils ne sont ni
écrits en base, ni journalisés, ni donnés aux plugins.

Le compte est partagé par toutes les instances : ses limites sont tenues par
``DebridAccount``, commun avec la remise du Stream quand la clé est la même.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ddl_bridge.integrations.alldebrid import (
    ACCOUNT_ERRORS,
    ERROR_CODES,
    AllDebridClient,
    AllDebridError,
)
from ddl_bridge.integrations.debrid_account import CONCURRENCY, DebridAccount, Pacer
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

if TYPE_CHECKING:
    from ddl_bridge.config import Settings
    from ddl_bridge.profiles import Profile
    from ddl_bridge.sdk import MediaType

log = logging.getLogger("ddl_bridge.inspection")

MAX_FILES = 32  # au-delà, la page désigne un lot : ambigu
NEGATIVE_SECONDS = 600.0  # refus définitif d'un lien
MAX_REMEMBERED = 5000

# Diagnostic du client AllDebrid → état du SDK.
STATES: dict[str, InspectionState] = {
    "hebergeur_non_pris_en_charge": "unsupported_host",
    "redirecteur_non_pris_en_charge": "unsupported_host",
    "fichier_introuvable": "not_found",
    "lien_protege": "denied",
    # Refus qui vise l'API elle-même (DNS filtrant, portail), pas le fichier.
    "destination_refusee": "unavailable",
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

# Le profil de l'opération en cours, et le type de média demandé : la variante
# « films » ou « séries » se choisit selon la release quand elle est connue.
_PROFILE: ContextVar[tuple[Profile | None, MediaType | str | None]] = ContextVar(
    "inspection_profile", default=(None, None)
)
# Consultations qui restent à la vérification en cours, toutes releases réunies.
_BUDGET: ContextVar[list[int] | None] = ContextVar("inspection_budget", default=None)


@contextmanager
def profile_allows(
    profile: Profile | None, media_type: MediaType | str | None = None
) -> Iterator[None]:
    token = _PROFILE.set((profile, media_type))
    try:
        yield
    finally:
        _PROFILE.reset(token)


def request_profile(profile: Profile | None, media_type: MediaType | str | None = None) -> None:
    """Pour la suite d'une requête HTTP : chacune a sa tâche, donc son contexte."""
    _PROFILE.set((profile, media_type))


def allowed_by_profile(media_type: MediaType | str | None = None) -> bool:
    profile, asked = _PROFILE.get()
    return profile is None or profile.for_type(media_type or asked).debrid_inspection


def budget_scope() -> int | None:
    """Ce qui distingue les consultations permises à une vérification."""
    budget = _BUDGET.get()
    return None if budget is None else id(budget)


@contextmanager
def operation_budget(limit: int | None) -> Iterator[None]:
    """Borne les appels réels d'une vérification ; les constats connus sont
    gratuits."""
    token = _BUDGET.set(None if limit is None else [limit])
    try:
        yield
    finally:
        _BUDGET.reset(token)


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
    """La préqualification, partagée par les instances."""

    def __init__(
        self,
        account: DebridAccount,
        *,
        virtual_hosts: tuple[str, ...] = ("alldebrid.com",),
        hosters: Callable[[], tuple[str, ...]] = tuple,
        cache_seconds: float = 900.0,
        max_per_operation: int = 64,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.account = account
        self.client = account.client
        self.configured = account.configured
        # Change avec la clé : ce qui a été obtenu avec une autre ne sert plus.
        self.generation = account.generation
        self.virtual_hosts = virtual_hosts
        self.hosters = hosters
        self.cache_seconds = cache_seconds
        self.max_per_operation = max(max_per_operation, CONCURRENCY)
        self.clock = clock
        self.closed = False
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

    def status(self) -> dict[str, Any]:
        """Pour la console : des compteurs et des états, aucune adresse."""
        blocked = self.account.blocked("inspection")
        retry_in = self.account.retry_in()
        return {
            "configured": self.configured,
            "state": "cle_absente"
            if not self.configured
            else blocked or ("limite_api" if retry_in else "pret"),
            "retry_in_seconds": int(retry_in),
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
            if (budget := _BUDGET.get()) is not None:
                if budget[0] <= 0:
                    return Record(Inspection(state="budget_exhausted"))
                budget[0] -= 1
            # Contexte vierge : les échanges avec le débrideur ne sont pas
            # imputés à la source qui a posé la question.
            task = asyncio.create_task(self._ask(source), context=Context())
            flight = self._flights[key] = _Flight(task)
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
        if self.account.blocked("inspection"):
            return Inspection(state="authentication_required")
        if delay := self.account.retry_in():
            return Inspection(state="rate_limited", retry_after=min(delay, 86400.0))
        return None

    async def _ask(self, source: DebridSource) -> Record:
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
        self.account.failed(error, "inspection")
        if error.code in ACCOUNT_ERRORS:
            return Record(Inspection(state="authentication_required"))
        if error.code == "limite_api":
            delay = min(self.account.retry_in() or 1.0, 86400.0)
            return Record(Inspection(state="rate_limited", retry_after=delay))
        return self._negative(_state(error.code))

    def _negative(self, state: InspectionState) -> Record:
        definitive = state not in TRANSIENT_STATES
        until = self.clock() + NEGATIVE_SECONDS if definitive else 0.0
        return Record(Inspection(state=state), until=until)

    async def _api(self, kind: str, operation: Callable[..., Any], argument: Any) -> dict:
        """Un appel à AllDebrid, par la porte du compte ; compté s'il part."""

        async def emit() -> dict:
            if self.closed:
                raise AllDebridError("erreur_reseau")
            self.calls[kind] += 1
            return await operation(argument)

        return await self.account.call("inspection", emit)

    async def _extract(self, url: str) -> list[str]:
        data = await self._api("redirector", self.client.redirector, url)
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
        data = await self._api("infos", self.client.infos, links)
        infos = data.get("infos")
        if not isinstance(infos, list):
            raise AllDebridError("reponse_invalide")
        asked = set(links)
        answered: set[str] = set()
        files: list[InspectionFile] = []
        private: dict[str, PrivateLink] = {}
        refusals: list[AllDebridError] = []
        for info in infos:
            if not isinstance(info, dict) or info.get("link") not in asked:
                raise AllDebridError("reponse_invalide")
            answered.add(info["link"])
            if error := info.get("error"):
                code = error.get("code") if isinstance(error, dict) else None
                refusals.append(AllDebridError(_code(code)))
                continue
            link, name, size = info["link"], info.get("filename"), info.get("size")
            host = _domain(info.get("hostDomain") or info.get("host"))
            if not isinstance(name, str) or not host:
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
                continue  # nom inexploitable : ce fichier seul est écarté
            if ident not in private:
                files.append(found)
                private[ident] = PrivateLink(link, host, name)
        # Une page dont une partie ne peut pas être vérifiée maintenant ne dit
        # rien de sûr : ni fichier complet, ni absence.
        for refusal in refusals:
            if _state(refusal.code) in TRANSIENT_STATES:
                return self._failed(refusal)
        if asked - answered:
            return Record(Inspection(state="unavailable"))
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


def _state(code: str) -> InspectionState:
    if code in ACCOUNT_ERRORS:
        return "authentication_required"
    return STATES.get(code, "unavailable")


_DOMAIN = re.compile(r"(?:[a-z0-9-]{1,63}\.)+[a-z][a-z0-9-]{1,62}")


def _domain(host: object) -> str:
    """Le domaine annoncé ; un nom court (« rapidgator ») n'en est pas un et
    rien n'est deviné."""
    if not isinstance(host, str):
        return ""
    host = host.strip().lower().rstrip(".")
    return host if _DOMAIN.fullmatch(host) else ""


def hub_from(
    settings: Settings,
    hosters: Callable[[], tuple[str, ...]],
    account: DebridAccount | None = None,
    pacer: Pacer | None = None,
) -> DebridHub | None:
    """Le service tel que la configuration le décrit ; None s'il est désactivé.
    ``account`` : celui qu'une autre opération utilise déjà avec la même clé."""
    if not settings.debrid_inspection_enabled:
        return None
    virtual: tuple[str, ...] = ("alldebrid.com",)
    if settings.alldebrid_api_url != OFFICIAL_APIS["alldebrid"]:
        # Recette : les liens virtuels du faux service.
        virtual += (urlsplit(settings.alldebrid_api_url).hostname or "",)
    key = settings.debrid_inspection_alldebrid_api_key
    if account is None:
        client = AllDebridClient(settings.alldebrid_api_url, key)
        account = DebridAccount(client, key=key, pacer=pacer)
    return DebridHub(
        account,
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
        # L'intention est celle de l'opération du noyau : un plugin qui annonce
        # « search » pendant une remise ne doit pas perdre ses liens.
        if intent in ("search", "grab"):
            intent = self._intent
        result = await super().inspect(source, intent=intent)
        self.seen[result.state] += 1
        if result.retry_after is not None:
            self.retry_after = max(self.retry_after or 0.0, result.retry_after)
        return result

    def incomplete(self) -> bool:
        """Quelque chose n'a pas pu être vérifié et pourrait l'être plus tard."""
        return any(state in TRANSIENT_STATES for state in self.seen)
