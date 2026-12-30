"""Capacités de RDT Client : quel débrideur, et quels hébergeurs.

Mode natif quand RDT expose ``GET /Api/Capabilities/DirectDownloads`` ; sinon,
et seulement sur un 404, mode compatible : le débrideur actif est lu dans
``GET /Api/Settings/Profile``, ses hébergeurs dans ses listes publiques. Un refus
d'accès, une panne ou une réponse illisible ne valent jamais « API absente ».
Aucune clé de débrideur n'est lue dans RDT.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ddl_bridge.integrations.debrid_account import account_identity
from ddl_bridge.integrations.debrid_hosts import (
    DiscoveryError,
    Hoster,
    HosterList,
    PublicHosterLists,
    domains,
    flag,
)
from ddl_bridge.integrations.rdt import RdtClient, RdtError
from ddl_bridge.net.http import Fetched, FetchError, RateLimited, parse_retry_after
from ddl_bridge.net.safety import BlockedDestination, host_matches
from ddl_bridge.resolve.hosts import hostname

if TYPE_CHECKING:
    from ddl_bridge.config import Settings

log = logging.getLogger("ddl_bridge.capabilities")

PROVIDERS = ("alldebrid", "realdebrid", "torbox", "debridlink", "premiumize", "highway")
# Première version officielle qui sait télécharger des liens avec ce débrideur.
DDL_SINCE = {
    "alldebrid": (2, 0, 147),
    "realdebrid": (2, 0, 147),
    "debridlink": (2, 0, 150),
    "torbox": (2, 0, 150),
}
# Aucune donnée ne sera jamais utilisable avec ces états : rien n'est conservé.
REFUSED = frozenset({"unsupported", "not_configured", "authentication_failed", "access_denied"})
_NATIVE_STATUSES = frozenset(
    {
        "available",
        "unsupported",
        "discovery_unsupported",
        "not_configured",
        "authentication_failed",
        "access_denied",
        "rate_limited",
        "provider_unavailable",
    }
)
NATIVE_PROBE_SECONDS = 3600.0
_VERSION = re.compile(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,5})")


@dataclass(frozen=True)
class Capabilities:
    provider: str | None = None  # None : inconnu, jamais « AllDebrid par défaut »
    mode: str = "none"  # native | compatible | none
    status: str = "unknown"
    ddl: bool | None = None  # None : impossible à dire
    listing: HosterList = field(default_factory=HosterList)
    account_specific: bool = False
    rdt_version: str = ""
    fetched_at: float | None = None  # horloge murale, pour l'affichage
    stale: bool = False  # dernier relevé réussi, conservé faute de mieux
    error: str = ""  # ce qui a empêché le dernier relevé
    # Empreinte du compte que RDT dit utiliser ; "" s'il ne le dit pas.
    account: str = field(default="", repr=False)
    account_stale: bool = False  # lu auparavant, plus confirmé
    retry_after: float | None = None  # demandé par RDT ou son débrideur

    @property
    def domains(self) -> tuple[str, ...]:
        found = [d for hoster in self.listing.hosters for d in hoster.domains]
        return tuple(dict.fromkeys([*found, *self.listing.unassigned]))

    def fingerprint(self) -> str:
        """Ce qui change un verdict : le débrideur et ses domaines, pas les
        états passagers des hébergeurs."""
        raw = f"{self.provider}|{self.ddl}|{self.account}|{','.join(sorted(self.domains))}"
        return hashlib.sha256(raw.encode()).hexdigest()


@dataclass(frozen=True)
class DownloadPolicy:
    """Ce qu'une remise à RDT peut utiliser, à cet instant."""

    allowed: bool
    origin: str  # rdt (découvert) | declared (réglages) | none
    reason: str = ""
    domains: tuple[str, ...] = ()
    blocked: tuple[tuple[str, str], ...] = ()  # (domaine, motif passager)
    provider: str = ""  # débrideur de RDT, pour les liens propres à l'un d'eux
    # Les liens virtuels de la préqualification viennent-ils du compte de RDT ?
    # same (constaté) | declared | different | expired | unknown
    account_check: str = "unknown"

    def verdict(self, url: str) -> tuple[str, bool]:
        """(motif du refus ou "", refus passager)."""
        host = hostname(url)
        if not any(host_matches(host, d) for d in self.domains):
            return "hebergeur_non_pris_en_charge", False
        for domain_, reason in self.blocked:
            if host_matches(host, domain_):
                return reason, True
        return "", False


_REFUSALS = {
    "not_configured": "debrideur_non_configure",
    "authentication_failed": "compte_debrideur_refuse",
    "access_denied": "compte_debrideur_refuse",
}


def declared_policy(settings: Settings) -> DownloadPolicy:
    allowed = settings.grab_supported
    reason = "" if allowed else "debrideur_sans_ddl"
    # La valeur par défaut du réglage ne dit rien du débrideur réel.
    name = (
        normalize_provider(settings.rdt_debrid_provider) or ""
        if "rdt_debrid_provider" in settings.model_fields_set
        else ""
    )
    return DownloadPolicy(
        allowed, "declared", reason, settings.rdt_supported_hosters, provider=name
    )


def download_policy(caps: Capabilities | None, settings: Settings) -> DownloadPolicy:
    """Le relevé fait foi. Les réglages historiques ne servent que s'il ne dit
    rien et qu'ils ont été écrits par l'administrateur : un défaut du bridge ne
    vaut jamais « le débrideur est AllDebrid »."""
    if caps is None:  # découverte désactivée
        return declared_policy(settings)
    if caps.status in REFUSED or caps.ddl is False:
        reason = _REFUSALS.get(caps.status, "debrideur_sans_ddl")
        return DownloadPolicy(False, "rdt", reason)
    if caps.ddl and caps.domains:
        blocked = []
        for hoster in caps.listing.hosters:
            if hoster.operational is False:
                why = "hebergeur_indisponible"
            elif hoster.quota_sufficient is False:
                why = "quota_hebergeur_atteint"
            elif hoster.accessible is False:
                why = "hebergeur_refuse_au_compte"
            else:
                continue
            blocked += [(d, why) for d in hoster.domains]
        return DownloadPolicy(
            True, "rdt", "", caps.domains, tuple(blocked), provider=caps.provider or ""
        )
    explicit = settings.model_fields_set
    hosters = settings.rdt_supported_hosters
    if caps.provider:
        same = (
            "rdt_debrid_provider" not in explicit
            or normalize_provider(settings.rdt_debrid_provider) == caps.provider
        )
        if same and "rdt_supported_hosters" in explicit:
            return DownloadPolicy(True, "declared", "", hosters, provider=caps.provider)
        return DownloadPolicy(False, "none", "hebergeurs_inconnus")
    if explicit & {"rdt_debrid_provider", "rdt_supported_hosters"}:
        return declared_policy(settings)
    return DownloadPolicy(False, "none", "capacites_rdt_inconnues")


def normalize_provider(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip().lower().replace("-", "").replace("_", "")
    return name if name in PROVIDERS else None


def parse_version(value: object) -> tuple[int, int, int] | None:
    match = _VERSION.match(value.strip()) if isinstance(value, str) else None
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def ddl_support(provider: str, version: tuple[int, int, int] | None) -> bool | None:
    since = DDL_SINCE.get(provider)
    if since is None:
        return False
    if version is None:  # version inconnue : seuls les débrideurs de toujours
        return True if since == (2, 0, 147) else None
    return version >= since


def parse_native(data: Any) -> Capabilities:
    """``DirectDownloadCapabilities``. Les champs inconnus sont ignorés ; un
    champ essentiel absent ou mal typé rend la réponse inutilisable."""
    if not (
        isinstance(data, dict)
        and isinstance(data.get("provider"), str)
        and isinstance(data.get("directDownloadsSupported"), bool)
        and isinstance(data.get("status"), str)
        and isinstance(data.get("hosters"), list)
    ):
        raise DiscoveryError("invalid_response")
    provider = normalize_provider(data["provider"])
    status = data["status"] if data["status"] in _NATIVE_STATUSES else "unknown"
    hosters = []
    if status not in REFUSED and status != "unknown":
        for entry in data["hosters"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                continue
            if not (listed := domains(entry.get("domains"))):
                continue
            state = entry.get("status")
            operational = flag(entry.get("operational"))
            quota = flag(entry.get("quotaSufficient"))
            hosters.append(
                Hoster(
                    entry["name"],
                    listed,
                    operational=False if state == "unavailable" else operational,
                    accessible=flag(entry.get("accountAccessible")),
                    quota_sufficient=False if state == "quota_exceeded" else quota,
                )
            )
    ddl = data["directDownloadsSupported"] if status != "unknown" else None
    unassigned = domains(data.get("unassignedDomains")) if hosters else ()
    return Capabilities(
        provider=provider,
        mode="native",
        status=status,
        ddl=False if status == "unsupported" else ddl,
        listing=HosterList(tuple(hosters), unassigned),
        account_specific=data.get("accountSpecific") is True,
        stale=data.get("stale") is True,
        retry_after=_until(data.get("retryAtUtc")),
    )


def _until(value: object) -> float | None:
    """Secondes jusqu'à une échéance annoncée en UTC, si elle est à venir."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:  # le contrat annonce de l'UTC
        moment = moment.replace(tzinfo=UTC)
    left = moment.timestamp() - time.time()
    return left if left > 0 else None


class CapabilityService:
    """Un relevé partagé : rafraîchi périodiquement, une seule fois même si
    plusieurs demandes l'attendent, et jamais réutilisé pour un autre débrideur."""

    def __init__(
        self,
        client: RdtClient,
        public: PublicHosterLists,
        *,
        ttl: float = 300.0,
        max_age: float = 6 * 3600.0,
        lists_ttl: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[Capabilities], None] | None = None,
        read_account: bool = False,
    ) -> None:
        self.client = client
        self.read_account = read_account
        self.public = public
        self.ttl = ttl
        self.max_age = max_age
        self.lists_ttl = lists_ttl
        self.clock = clock
        self.on_change = on_change
        self._value = Capabilities()
        self._good_at: float | None = None  # dernier relevé exploitable
        self._account_at = 0.0  # dernière lecture du compte
        # Au-delà, un nom de compte non relu n'autorise plus une remise.
        self.account_max_age = max(2 * ttl, 600.0)
        self._next = 0.0  # pas de nouvel appel avant
        self._flight: asyncio.Task | None = None
        self._lists: dict[str, tuple[float, HosterList]] = {}
        self._failures = 0
        # RDT journalise chaque 404 : l'API native n'est redemandée qu'une fois
        # par heure, ou quand sa version change.
        self._native_absent_until = 0.0

    async def close(self) -> None:
        if self._flight is not None:
            self._flight.cancel()
            await asyncio.gather(self._flight, return_exceptions=True)
        await self.public.close()

    def current(self) -> Capabilities:
        """Sans appel. Un relevé trop vieux n'est plus une information."""
        value = self._value
        if self._good_at is not None and self.clock() - self._good_at > self.max_age:
            return Capabilities(status="expired", error=value.error, mode=value.mode)
        if value.account and self.clock() - self._account_at > self.account_max_age:
            return replace(value, account="", account_stale=True)
        return value

    async def ensure(self, wait: float = 5.0) -> Capabilities:
        """Relevé à jour si possible, sans faire attendre une demande plus de
        ``wait`` secondes : l'appel continue et servira la suivante."""
        if self.clock() >= self._next:
            await asyncio.wait({self._start()}, timeout=wait)
        return self.current()

    async def refresh(self) -> Capabilities:
        await asyncio.shield(self._start())
        return self.current()

    def _start(self) -> asyncio.Task:
        task = self._flight
        if task is None or task.done():
            task = self._flight = asyncio.create_task(self._refresh())
        return task

    async def run_forever(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.ensure()
            except Exception as exc:  # la boucle ne doit pas mourir
                log.error("capacités : %s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), max(1.0, self._next - self.clock()))
            except TimeoutError:
                pass

    async def _refresh(self) -> None:
        before = self.current()
        try:
            found = await self._discover(before)
        except DiscoveryError as exc:
            self._failed(before, exc)
        except RateLimited as exc:
            self._failed(before, DiscoveryError("rate_limited", exc.retry_after))
        except (FetchError, BlockedDestination):
            self._failed(before, DiscoveryError("rdt_unreachable"))
        except RdtError as exc:
            # 403 après une connexion acceptée : le compte n'a pas le droit.
            name = "rdt_forbidden" if exc.status == 403 else "rdt_auth_failed"
            self._failed(before, DiscoveryError(name))
        except Exception as exc:  # jamais de relevé partiel
            log.warning("découverte : %s", type(exc).__name__)
            self._failed(before, DiscoveryError("invalid_response"))
        else:
            self._failures = 0
            usable = found.status == "available" or found.status in REFUSED
            self._good_at = self.clock() if usable else self._good_at
            self._account_at = self.clock() if found.account else self._account_at
            if not found.account and (before.account or before.account_stale):
                found = replace(found, account_stale=True)
            self._next = self.clock() + (self.ttl if usable else self._backoff(None))
            if found.retry_after:
                self._next = max(self._next, self.clock() + found.retry_after)
            self._publish(before, replace(found, fetched_at=time.time()))

    def _backoff(self, retry_after: float | None) -> float:
        self._failures += 1
        if retry_after is not None:  # jamais avant l'échéance demandée
            return min(max(retry_after, 15.0), 86400.0)
        return min(15.0 * 2 ** min(self._failures - 1, 5), 900.0)

    def _failed(self, before: Capabilities, error: DiscoveryError) -> None:
        self._next = self.clock() + self._backoff(error.retry_after)
        known: Capabilities | None = error.known
        if known is not None and known.provider != before.provider:
            # Un autre débrideur : rien de l'ancien n'est repris.
            value = replace(known, status=error.status, error=error.status)
            self._good_at = None
            self._account_at = self.clock() if known.account else self._account_at
        elif before.listing.hosters and before.ddl:
            # Le dernier relevé reste, sans ce qui dépendait du compte.
            kept = tuple(
                replace(h, accessible=None, quota_sufficient=None) for h in before.listing.hosters
            )
            listing = replace(before.listing, hosters=kept)
            value = replace(before, listing=listing, stale=True, error=error.status)
            # Le compte, lui, ne survit pas à un relevé manqué.
            if before.account:
                value = replace(value, account="", account_stale=True)
        else:
            value = Capabilities(
                provider=before.provider,
                mode=before.mode,
                status=error.status,
                ddl=before.ddl,
                rdt_version=before.rdt_version,
                error=error.status,
                account_stale=bool(before.account) or before.account_stale,
            )
        if known is not None and known.account:  # lu pendant ce relevé
            value = replace(value, account=known.account, account_stale=False)
            self._account_at = self.clock()
        self._publish(before, value)

    def _publish(self, before: Capabilities, value: Capabilities) -> None:
        self._value = value
        if (before.provider, before.status, before.error) != (
            value.provider,
            value.status,
            value.error,
        ):
            log.info(
                "capacités RDT : débrideur=%s mode=%s état=%s hébergeurs=%d%s",
                value.provider or "inconnu",
                value.mode,
                value.status,
                len(value.listing.hosters),
                f" dernier échec={value.error}" if value.error else "",
            )
        if self.on_change is not None and before.fingerprint() != value.fingerprint():
            self.on_change(value)

    # -- les deux modes ---------------------------------------------------

    async def _discover(self, before: Capabilities) -> Capabilities:
        if self.clock() < self._native_absent_until:
            found = await self._compatible(before)
            if found.rdt_version == before.rdt_version:
                return found
            self._native_absent_until = 0.0
        response = await self.client.direct_downloads()
        if response.status == 404:
            self._native_absent_until = self.clock() + NATIVE_PROBE_SECONDS
            return await self._compatible(before)
        native = parse_native(_json(response))
        if native.status in ("rate_limited", "provider_unavailable") and not native.listing.hosters:
            raise DiscoveryError(native.status, native.retry_after, known=native)
        if native.status == "discovery_unsupported" and native.provider:
            try:
                listing = await self._public(native.provider)
            except DiscoveryError as exc:
                # Sans la liste, rester sur CE débrideur, sans les hébergeurs d'un autre.
                known = replace(native, listing=HosterList())
                raise DiscoveryError(exc.status, exc.retry_after, known) from None
            native = replace(native, status="available", listing=listing)
        if self.read_account and native.provider == "alldebrid" and native.status not in REFUSED:
            return replace(native, account=await self._account(native.provider))
        return native

    async def _account(self, provider: str) -> str:
        """En mode natif, le compte se lit à part ; son absence ne casse rien."""
        try:
            data = _json(await self.client.profile())
        except (DiscoveryError, RateLimited, FetchError, BlockedDestination, RdtError):
            return ""
        if not isinstance(data, dict) or normalize_provider(data.get("provider")) != provider:
            return ""
        return account_identity(data.get("userName"))

    async def _compatible(self, before: Capabilities) -> Capabilities:
        data = _json(await self.client.profile())
        if not isinstance(data, dict) or not isinstance(data.get("provider"), str):
            raise DiscoveryError("invalid_response")
        provider = normalize_provider(data["provider"])
        raw = data.get("currentVersion")
        version = parse_version(raw)
        base = Capabilities(
            provider=provider,
            mode="compatible",
            rdt_version=raw[:20] if version and isinstance(raw, str) else "",
            account=account_identity(data.get("userName")),
        )
        if provider is None:  # un débrideur inconnu d'ici : rien n'est supposé
            return replace(base, status="unknown")
        ddl = ddl_support(provider, version)
        if ddl is False:
            return replace(base, status="unsupported", ddl=False)
        try:
            listing = await self._public(provider)
        except DiscoveryError as exc:
            if exc.status == "discovery_unsupported":
                return replace(base, status="discovery_unsupported", ddl=ddl)
            known = replace(base, ddl=ddl)
            raise DiscoveryError(exc.status, exc.retry_after, known) from None
        return replace(base, status="available", ddl=ddl, listing=listing)

    async def _public(self, provider: str) -> HosterList:
        cached = self._lists.get(provider)
        if cached and self.clock() - cached[0] < self.lists_ttl:
            return cached[1]
        listing = await self.public.fetch(provider)
        self._lists = {provider: (self.clock(), listing)}
        return listing


def _json(response: Fetched) -> Any:
    if response.status in (401, 403):
        raise DiscoveryError("rdt_auth_failed")
    if response.status == 429:
        raise DiscoveryError("rate_limited", parse_retry_after(response.headers.get("retry-after")))
    if response.status != 200:
        raise DiscoveryError("rdt_unreachable")
    try:
        return response.json()
    except ValueError:
        raise DiscoveryError("invalid_response") from None
