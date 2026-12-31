"""Pipeline de résolution : liens d'un fournisseur → états vérifiés."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from ddl_bridge.db.database import Database
from ddl_bridge.integrations.debrid_service import (
    PrivateLink,
    budget_scope,
    operation_budget,
)
from ddl_bridge.net.http import (
    DomainLimiter,
    Fetched,
    FetchError,
    QueueClock,
    RateLimited,
    SafeHttp,
    TooManyRedirects,
    queued_time,
)
from ddl_bridge.net.safety import BlockedDestination, HostPolicy, origin
from ddl_bridge.parsing.release import parse_release
from ddl_bridge.providers.registry import Instance, ProviderRegistry
from ddl_bridge.resolve.media import magic_is_video
from ddl_bridge.resolve.pages import analyze_page, is_hoster
from ddl_bridge.resolve.renderer import MAX_HTML, RenderTrace, Verdict, rendering
from ddl_bridge.sdk import (
    Candidate,
    InteractionRequired,
    InteractionResume,
    InteractionSignal,
    MediaType,
    OperationSignal,
    ProviderOperationError,
    Release,
    RenderFailure,
    Resolution,
    contradiction,
    substituted,
)
from ddl_bridge.sdk import ResolutionState as State
from ddl_bridge.sdk.debrid import DebridSource, Inspection, InspectionIntent
from ddl_bridge.search.engine import Stored, supersede

log = logging.getLogger("ddl_bridge.resolve")
PROBE_BYTES = 1024
PAGE_BYTES = 128 * 1024
MAX_HOPS = 5
MAX_PACKAGES = 6
EXPIRY_MARGIN = 60
FAILURES_BEFORE_PAUSE = 3  # échecs de suite d'une source avant de la laisser
PAUSE_SECONDS = 30
RESOLUTION_FORMAT = 4  # à incrémenter quand les contrôles d'une résolution changent
SUBSTITUTED = "fichier_substitue"
CROWDED = "quota_occupe"  # le quota du domaine a mangé le délai : pas un verdict
DEBRIDER = "alldebrid"  # seul débrideur dont le noyau sait lire une page intermédiaire
PRIVATE_SECONDS = 60  # un lien virtuel n'est repris que pour les demandes rapprochées
# Refus imputables à NOTRE propre délai ou budget d'inspection, jamais à l'état du
# lien : comme Crowded, ils ne sont pas écrits en base. Sinon un grab juste après une
# recherche écourtée relirait un faux « mort » et échouerait tout le temps du cache.
UNRETAINED = frozenset({"delai_depasse", "erreur_inspection"})
# En-têtes que le client HTTP garde en changeant d'origine et dont un lecteur peut
# avoir besoin (voir net/http.py).
_KEPT_ACROSS_ORIGINS = frozenset({"accept", "accept-language", "user-agent"})
# Constat de préqualification → verdict sur le lien.
_INSPECTION_VERDICTS = {
    "disabled": (State.UNAVAILABLE, "inspection_desactivee"),  # clé absente
    "denied": (State.UNAVAILABLE, "domaine_non_autorise"),
    "unsupported_host": (State.UNAVAILABLE, "hebergeur_non_pris_en_charge"),
    "not_found": (State.UNAVAILABLE, "fichier_introuvable"),
    "ambiguous": (State.UNAVAILABLE, "fichier_ambigu"),
    "authentication_required": (State.AUTH_REQUIRED, "compte_debrideur_refuse"),
    "rate_limited": (State.RATE_LIMITED, "limite_de_debit"),
    "unavailable": (State.ERROR, "erreur_reseau"),
    "timeout": (State.ERROR, "delai_depasse"),
    "budget_exhausted": (State.ERROR, "delai_depasse"),
    "expired": (State.ERROR, "delai_depasse"),
    "invalid_response": (State.ERROR, "reponse_debrideur_invalide"),
    "human_verification": (State.INTERACTION_REQUIRED, "verification_humaine"),
}
# Refus qui peuvent disparaître d'eux-mêmes : la version n'est pas tenue pour morte.
RENDER_DOWN = "rendu_indisponible"
TRANSIENT = frozenset(
    {"delai_depasse", "erreur_reseau", CROWDED, "http_502", "http_504", RENDER_DOWN}
    # Préqualification impossible pour l'instant : la version reste à revoir.
    | {"compte_debrideur_refuse", "reponse_debrideur_invalide", "erreur_inspection"}
    | {"inspection_desactivee"}
)
RENDER_OUTAGES = frozenset(
    {
        Verdict.UNAVAILABLE,
        Verdict.TIMEOUT,
        Verdict.INVALID_RESPONSE,
        Verdict.ERROR,  # page non chargée : rien de définitif
    }
)
CANCEL_GRACE = 0.25  # attente maximale d'un appel interrompu qui tarde à rendre la main
AWAIT_SECONDS = 60.0  # après une demande d'action humaine
# Entre une taille annoncée (« 4,2 Go », en Gio ou en Go) et des octets de liens.
DECLARED_TOLERANCE = 0.12
_PART_RE = re.compile(r"\.part0*(\d+)\.rar(?:\.html?)?$", re.IGNORECASE)
_VOLUME_RE = re.compile(r"\.(?:r\d{2}|z\d{2}|7z\.\d{3})$", re.IGNORECASE)


def _wrong_volume(filename: str, part: int | None) -> str:
    """Un volume d'archive isolé n'est pas le fichier : la remise serait
    incomplète. ``part`` : la partie que le candidat annonce."""
    if match := _PART_RE.search(filename):
        if part is None:
            return "archive_incomplete"
        return "" if int(match.group(1)) == part else "autre_partie"
    return "archive_incomplete" if part is None and _VOLUME_RE.search(filename) else ""


def _file_name(candidate: Candidate) -> str:
    return candidate.filename or urlsplit(candidate.url).path.rsplit("/", 1)[-1]


def part_number(candidate: Candidate) -> int | None:
    """Champ explicite, sinon ``.partN.rar`` dans le nom de fichier ou l'URL."""
    if candidate.part is not None:
        return candidate.part
    for name in (candidate.filename or "", urlsplit(candidate.url).path):
        if match := _PART_RE.search(name):
            return int(match.group(1))
    return None


def _episode_marker(candidate: Candidate) -> str:
    parsed = parse_release(_file_name(candidate))
    return f"{parsed.season}:{parsed.episodes}"


def _link_slot(candidate: Candidate) -> str:
    """Ce qu'un lien remplace d'une réponse à l'autre : même hébergeur, même
    conditionnement, même épisode, même partie."""
    host = urlsplit(candidate.url).hostname
    marker, part = _episode_marker(candidate), part_number(candidate)
    return f"lien:{host}|{candidate.package}|{marker}|{part}"


def _probe_slot(candidate: Candidate) -> str:
    """Le fichier qu'une sonde mesure, quelle que soit son adresse du moment."""
    marker, part = _episode_marker(candidate), part_number(candidate)
    return f"sonde:{candidate.package}|{marker}|{part}|{candidate.filename or ''}"


def _repeated(slots: list[str]) -> set[str]:
    return {slot for slot, count in Counter(slots).items() if count > 1}


def one_file(release: Release) -> bool:
    """La taille annoncée est celle d'un seul fichier, pas d'un ensemble."""
    return release.type == "movie" or len(release.episodes) == 1


def _expired(expires_at: float | None) -> bool:
    return expires_at is not None and expires_at - EXPIRY_MARGIN <= time.time()


def _looks_like_html(response: Fetched) -> bool:
    head = response.body[:256].lstrip().lower()
    return response.content_type in ("text/html", "application/xhtml+xml") or head.startswith(
        (b"<!doctype", b"<html", b"<head", b"<script")
    )


def _total_size(response: Fetched) -> int | None:
    match = re.search(r"/(\d+)\s*$", response.headers.get("content-range", ""))
    if match:
        return int(match.group(1))
    length = response.headers.get("content-length", "")
    return int(length) if response.status == 200 and length.isdigit() else None


# (motif du refus ou "", refus passager) : ce qu'une sortie n'accepte pas.
Accept = Callable[[Resolution], tuple[str, bool]]


@dataclass
class Package:
    member: Stored
    name: str
    candidates: list[Candidate]
    resolutions: list[Resolution] = field(default_factory=list)


@dataclass
class Qualification:
    packages: list[Package] = field(default_factory=list)  # conditionnements utilisables
    excluded: Counter = field(default_factory=Counter)  # état → nombre de candidats
    work: set[str] = field(default_factory=set)  # ce qui a dû être vérifié à nouveau
    verdicts: dict[str, Counter[str]] = field(default_factory=dict)  # par groupe, cache compris
    failed: bool = False  # la source n'a pas répondu correctement
    unknown: bool = False  # sans appel, rien ne permet de conclure
    transient: bool = False  # refusée pour une raison peut-être passagère
    interactions: dict[str, InteractionSignal] = field(default_factory=dict)
    resumes: dict[str, InteractionResume] = field(default_factory=dict)

    @property
    def fresh(self) -> bool:
        return bool(self.work)

    @property
    def usable(self) -> bool:
        return bool(self.packages)


def restrict(
    result: Qualification,
    accept: Accept | None,
    select: Callable[[Package], str] | None = None,
) -> None:
    """Écarter les conditionnements dont un lien, vérifié, ne sert pas à cette
    sortie. Le verdict du lien, lui, reste celui qui a été mémorisé."""
    kept = []
    for package in result.packages:
        refused = (
            next((r for r in map(accept, package.resolutions) if r[0]), None) if accept else None
        )
        if refused is None and select is not None and (reason := select(package)):
            refused = (reason, False)
        if refused is None:
            kept.append(package)
        else:
            result.excluded[refused[0]] += 1
            result.transient |= refused[1]
    result.packages = kept


def _private_address(result: Resolution) -> bool:
    """Ce qui ne doit pas être écrit : des en-têtes, ou l'adresse d'un fichier à
    paramètres, qui sont souvent une signature ou un jeton."""
    if result.needs_headers or result.headers:
        return True
    if result.state not in (State.PLAYABLE_HTTP, State.PLAYABLE_HLS) or not result.url:
        return False
    return bool(urlsplit(result.url).query)


def split_packages(candidates: list[Candidate]) -> list[tuple[str, list[Candidate]]]:
    packages: dict[str, list[Candidate]] = {}
    for index, candidate in enumerate(candidates):
        name = candidate.package
        if not name and part_number(candidate) is not None:
            # Les parties d'une même archive chez un même hébergeur.
            stem = _file_name(candidate)
            stem = _PART_RE.sub("", stem) if _PART_RE.search(stem) else ""
            name = f"{urlsplit(candidate.url).hostname}/{stem}"
        # Sans indication, chaque lien est un miroir indépendant.
        name = name or f"#{index}"
        packages.setdefault(name, []).append(candidate)
    return list(packages.items())


def is_complete(candidates: list[Candidate]) -> bool:
    """Une archive multipartie doit avoir toutes ses parties."""
    numbers = [n for c in candidates if (n := part_number(c)) is not None]
    totals = {c.parts_total for c in candidates if c.parts_total}
    if not numbers and not totals:
        return True
    total = max(totals) if totals else max(numbers)
    return set(numbers) >= set(range(1, total + 1))


# Vrai pendant une recherche (et non une remise ou une lecture) : la pause d'une
# source s'applique. Et, pour les verdicts déjà connus, l'interdiction d'appeler.
_SEARCH: ContextVar[bool] = ContextVar("search", default=False)
_OFFLINE: ContextVar[bool] = ContextVar("offline", default=False)


@contextmanager
def searching() -> Iterator[None]:
    token = _SEARCH.set(True)
    try:
        yield
    finally:
        _SEARCH.reset(token)


class Crowded(TimeoutError):
    """Délai dépassé surtout à attendre le quota du domaine."""


def _ours() -> bool:
    """L'interruption vient-elle de nous, et non d'une tâche propre au plugin ?"""
    task = asyncio.current_task()
    return task is None or task.cancelling() > 0


class ReadOnly:
    """La base, sans les écritures."""

    def __init__(self, db: Database) -> None:
        self.fetchone = db.fetchone
        self.fetchall = db.fetchall

    def execute(self, sql: str, params: tuple = ()) -> int:
        return 0


def _render_fault(renders: RenderTrace) -> bool:
    """L'appel a échoué à cause du service de rendu, pas de la source."""
    outages = renders.service_statuses() & RENDER_OUTAGES
    return bool(outages) or renders.interrupted


class Resolver:
    def __init__(
        self,
        db: Database,
        registry: ProviderRegistry,
        limiter: DomainLimiter,
        hosters: tuple[str, ...],
        *,
        ttl: int = 900,
        settings_key: str = "",
        titles: Callable[[Stored], Awaitable[tuple[str, ...]]] | None = None,
    ) -> None:
        self.db = db
        self.registry = registry
        self.limiter = limiter
        self.hosters = hosters
        self.ttl = ttl
        self.settings_key = settings_key  # réglages globaux qui changent un verdict
        self.hosters_key = ""  # hébergeurs découverts, s'ils diffèrent des réglages
        self._declared = frozenset(hosters)
        self.titles = titles  # titres connus d'une œuvre, demandés au besoin
        self._probes: dict[str, SafeHttp] = {}
        self._links: dict[str, tuple[float, list[Candidate], str]] = {}
        # Verdicts sur des liens virtuels de débrideur : en mémoire seulement.
        self._private: dict[tuple[str, str], tuple[float, Resolution]] = {}
        self._unverified: set[str] = set()  # liens amputés faute de vérification
        self._credentials: dict[str, str] = {}
        self._failures: dict[str, tuple[int, float]] = {}  # source → (échecs, reprise)
        self._stalls: dict[str, tuple[int, float]] = {}  # idem, pour les délais dépassés
        self._stall_marks: dict[str, float] = {}  # dernier dépassement compté
        # Action humaine demandée, par source ou par version : ne pas la
        # redemander à chaque recherche.
        self._awaiting: dict[str, tuple[float, InteractionSignal, str]] = {}
        # Un seul appel à la source par version, quel que soit le nombre d'attentes.
        self._flights: dict[tuple[str, bool, str, str], list] = {}
        self._lingering: set[asyncio.Task] = set()  # interrompus, pas encore rendus
        self.stats: dict[str, Counter] = {}
        self.last_operation: dict[str, dict] = {}

    def set_hosters(self, hosters: tuple[str, ...]) -> None:
        """Domaines reconnus comme liens d'hébergeur. Un changement écarte les
        verdicts mémorisés avec les précédents."""
        self.hosters = hosters
        current = frozenset(hosters)
        self.hosters_key = (
            ""
            if current == self._declared
            else hashlib.sha256(",".join(sorted(current)).encode()).hexdigest()
        )

    def observer(self) -> Resolver:
        """Les mêmes vérifications sans trace : ni verdict mémorisé, ni taille de
        référence, ni retrait d'édition, ni pause de source. Pour le diagnostic.
        """
        view = copy.copy(self)
        view.db = ReadOnly(self.db)  # type: ignore[assignment]
        view._links = {}
        view._private = {}
        view._unverified = set()
        view._credentials = dict(self._credentials)
        view._failures = dict(self._failures)
        view._stalls = dict(self._stalls)
        view._stall_marks = dict(self._stall_marks)
        view._awaiting = dict(self._awaiting)
        view._flights = {}
        view._lingering = set()
        view.stats = {}
        view.last_operation = {}
        return view

    async def close(self) -> None:
        for client in self._probes.values():
            await client.close()

    async def reset_provider_state(self, changed: set[str]) -> None:
        """Vider les candidats et les clients liés à l'ancienne politique réseau."""
        self._links.clear()
        self._private.clear()
        self._flights.clear()  # les attentes en cours finissent sur l'ancien appel
        for name in changed:
            self.forget_failures(name)
            self._credentials.pop(name, None)
            self.stats.pop(name, None)
            self.last_operation.pop(name, None)
            client = self._probes.pop(name, None)
            if client is not None:
                try:
                    await client.close()
                except Exception as exc:
                    log.warning("fermeture sonde %s : %s", name, type(exc).__name__)

    def _probe_client(self, instance: Instance) -> SafeHttp:
        client = self._probes.get(instance.id)
        if client is None:
            # Tout domaine public ; les adresses privées restent limitées aux
            # exceptions explicites de l'instance.
            policy = HostPolicy(None, instance.policy.private_hosts)
            client = self._probes[instance.id] = SafeHttp(
                policy, self.limiter, timeout=instance.timeout, max_attempts=1
            )
        return client

    async def candidates(
        self,
        item: Stored,
        *,
        fresh: bool = False,
        work: set[str] | None = None,
        failed: set[str] | None = None,
        interactions: dict[str, InteractionSignal] | None = None,
        resume: InteractionResume | None = None,
    ) -> list[Candidate]:
        instance = self.registry.get(item.release.provider)
        if instance is None or item.superseded:
            return []
        epoch = instance.secrets()
        if self._credentials.setdefault(instance.id, epoch) != epoch:
            self._credentials[instance.id] = epoch
            self.forget_failures(instance.id)
        for ident in (instance.id, item.id):
            pending = self._awaiting.get(ident)
            if pending is not None and pending[2] != epoch:
                self._awaiting.pop(ident, None)
        cached = self._links.get(item.id)
        if (
            cached
            and cached[2] == self._link_tag(instance, item, epoch)
            and resume is None
            and not fresh
            and cached[0] > time.monotonic()
        ):
            return list(cached[1])
        _, resume_at = self._failures.get(instance.id, (0, 0.0))
        # La pause protège les recherches ; une remise essaie quand même. Une
        # connexion demandée pour toute la source la met en pause de même.
        resume_at = max(resume_at, self._awaiting.get(instance.id, (0.0, None))[0])
        paused = not fresh and _SEARCH.get() and resume_at > time.monotonic()
        if _OFFLINE.get() or paused:
            until, waiting, _ = self._awaiting.get(instance.id, (0.0, None, ""))
            if waiting is not None and until > time.monotonic() and interactions is not None:
                interactions[item.id] = waiting
            return []  # source en panne : ne rien dépenser pour elle
        if not fresh and resume is None and _SEARCH.get():
            until, waiting, _ = self._awaiting.get(item.id, (0.0, None, ""))
            if waiting is not None and until > time.monotonic():
                if interactions is not None:
                    interactions[item.id] = waiting
                return []
        if work is not None:
            work.add(item.id)
        links, ok, signal = await self._shared(instance, item, fresh, resume, epoch)
        if not ok and failed is not None:
            failed.add(item.id)  # un échec n'est pas une liste vide
        if signal is not None and interactions is not None:
            interactions[item.id] = signal
        return list(links)

    def _link_tag(self, instance: Instance, item: Stored, epoch: str) -> str:
        """Ce sous quoi des liens ont été obtenus : configuration, secrets,
        préqualification. Un appel fini après un rechargement ne resert pas."""
        return f"{instance.fingerprint}\x1f{epoch}{instance.inspection_key(item.release.type)}"

    async def _shared(
        self,
        instance: Instance,
        item: Stored,
        fresh: bool,
        resume: InteractionResume | None = None,
        epoch: str = "",
    ) -> tuple[list[Candidate], bool, InteractionSignal | None]:
        key = (
            "links",
            item.id,
            fresh,
            resume.id if resume else "",
            self._link_tag(instance, item, epoch),
            self._usage(instance),
        )
        return await self._once(key, lambda: self._ask(instance, item, resume, epoch))

    @staticmethod
    def _usage(instance: Instance) -> tuple | None:
        """Recherche et remise consultent le débrideur sous des quotas différents,
        et chaque vérification a son propre nombre de consultations."""
        return (_SEARCH.get(), budget_scope()) if instance.hub is not None else None

    async def _once(self, key: tuple, call: Callable[[], Coroutine]):
        """Les demandes simultanées d'une même clé attendent le même appel ; il
        n'est interrompu que lorsque plus personne ne l'attend."""
        flight = self._flights.get(key)
        if flight is None:
            clock = QueueClock()  # propre à l'appel : il sert toutes les attentes
            token = queued_time.set(clock)
            try:
                task = asyncio.create_task(call())
            finally:
                queued_time.reset(token)
            flight = self._flights[key] = [task, 0, clock]
        task, clock = flight[0], flight[2]
        flight[1] += 1
        mine, joined = queued_time.get(), clock.seconds()
        try:
            return await asyncio.shield(task)
        finally:
            if mine is not None:
                mine.add(clock.seconds() - joined)
            flight[1] -= 1
            if not flight[1] or task.done():
                if self._flights.get(key) is flight:
                    del self._flights[key]
                if not flight[1] and not task.done():
                    await self._drop(task)

    async def _drop(self, task: asyncio.Task) -> None:
        """Interrompre un appel sans attendre indéfiniment qu'il rende la main."""
        task.cancel()
        self._lingering.add(task)
        task.add_done_callback(self._forget)
        await asyncio.wait([task], timeout=CANCEL_GRACE)

    def _forget(self, task: asyncio.Task) -> None:
        self._lingering.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            log.warning("appel interrompu : %s", type(error).__name__)

    async def _bounded(self, call: Awaitable, timeout: float, renders: RenderTrace | None = None):
        """``wait_for`` qui distingue une source lente d'un quota occupé, et
        n'attend pas indéfiniment un appel interrompu qui tarde à rendre la main."""
        clock = queued_time.get() or QueueClock()
        token = queued_time.set(clock)
        try:
            with rendering(time.monotonic() + timeout, renders):
                task = asyncio.ensure_future(call)
        finally:
            queued_time.reset(token)
        before = clock.seconds()
        try:
            done, _ = await asyncio.wait([task], timeout=timeout)
        except asyncio.CancelledError:
            await self._drop(task)
            raise
        if done:
            return task.result()
        waited = clock.seconds() - before
        await self._drop(task)
        raise Crowded if waited >= timeout / 2 else TimeoutError

    async def _ask(
        self,
        instance: Instance,
        item: Stored,
        resume: InteractionResume | None = None,
        epoch: str = "",
    ) -> tuple[list[Candidate], bool, InteractionSignal | None]:
        renders = RenderTrace(label=item.id[:12])
        intent: InspectionIntent = "search" if _SEARCH.get() else "grab"
        inspected = None
        try:
            # Une portée pour ``details`` puis les liens : chacun a son délai.
            async with instance.inspecting(
                intent, instance.timeout * 1.8, item.release.type
            ) as inspected:
                current = await self._bounded(
                    instance.provider.details(item.release), instance.timeout, renders
                )
                links = await self._bounded(
                    instance.provider.resume_interaction(item.release, resume)
                    if resume is not None
                    else instance.provider.get_links(item.release),
                    instance.timeout,
                    renders,
                )
        except Crowded:
            log.warning("quota réseau occupé pour %s", instance.id)
            return [], False, None
        except InteractionRequired as exc:  # ni panne ni réponse vide
            if instance.secrets() != epoch:
                return [], False, None
            signal = exc.signal
            # Une connexion ou une session concerne toute la source, le reste
            # seulement la version.
            account = signal.stage in ("search", "login") or signal.reason != "human_verification"
            if len(self._awaiting) > 2000:
                self._awaiting.clear()
            self._awaiting[instance.id if account else item.id] = (
                time.monotonic() + AWAIT_SECONDS,
                signal,
                epoch,
            )
            self.stats.setdefault(instance.id, Counter())[State.INTERACTION_REQUIRED.value] += 1
            self.last_operation[instance.id] = exc.signal.model_dump()
            return [], True, exc.signal
        except ProviderOperationError as exc:
            if instance.secrets() != epoch:
                return [], False, None
            self.last_operation[instance.id] = exc.signal.model_dump()
            self.stats.setdefault(instance.id, Counter())[exc.signal.reason] += 1
            self._failed(instance.id)
            return [], False, None
        except asyncio.CancelledError:
            if _ours():
                raise
            log.warning("liens de %s : tâche du plugin interrompue", instance.id)
            self._failed(instance.id)
            return [], False, None
        except Exception as exc:
            log.warning("liens de %s indisponibles (%s)", instance.id, type(exc).__name__)
            if not _render_fault(renders):
                self._failed(instance.id)
            return self._unrendered(instance, item, renders, epoch)
        if instance.secrets() != epoch:
            return [], False, None
        if not links and (renders.statuses() or renders.interrupted):
            # Un rendu impossible n'est pas « aucun lien » : rien n'est retenu.
            return self._unrendered(instance, item, renders, epoch)
        unverified = inspected is not None and inspected.incomplete()
        if not links and unverified:
            return [], False, None  # non vérifié n'est pas « aucun lien »
        self._failures.pop(instance.id, None)
        self.last_operation.pop(instance.id, None)
        self._awaiting.pop(instance.id, None)
        self._awaiting.pop(item.id, None)
        links = self._unchanged(item, current, links)
        if len(self._links) > 2000:
            self._links.clear()
        partial = renders.statuses() - {Verdict.DISABLED, Verdict.NOT_ALLOWED}
        if unverified:  # liste peut-être amputée : ni retenue, ni jugée définitive
            self._unverified.add(item.id)
        else:
            self._unverified.discard(item.id)
        # Une liste vide aussi remplace l'ancienne.
        if not item.superseded and not partial and not unverified:
            tag = self._link_tag(instance, item, epoch)
            self._links[item.id] = (time.monotonic() + min(self.ttl, 300), list(links), tag)
        return links, True, None

    def _unrendered(
        self, instance: Instance, item: Stored, renders: RenderTrace, epoch: str
    ) -> tuple[list[Candidate], bool, InteractionSignal | None]:
        """Pas de liens à cause d'un rendu : ni réponse vide, ni verdict."""
        if Verdict.INTERACTION_REQUIRED not in renders.source_statuses():
            return [], False, None
        signal = InteractionSignal(stage="links", reason="human_verification")
        self._awaiting[item.id] = (time.monotonic() + AWAIT_SECONDS, signal, epoch)
        self.stats.setdefault(instance.id, Counter())[State.INTERACTION_REQUIRED.value] += 1
        return [], True, signal

    def _failed(self, name: str, table: dict[str, tuple[int, float]] | None = None) -> None:
        table = self._failures if table is None else table
        failures, _ = table.get(name, (0, 0.0))
        pause = PAUSE_SECONDS if failures + 1 >= FAILURES_BEFORE_PAUSE else 0
        table[name] = (failures + 1, time.monotonic() + pause)

    def paused(self, name: str) -> bool:
        instance = self.registry.get(name)
        if instance is not None:
            epoch = instance.secrets()
            if self._credentials.setdefault(name, epoch) != epoch:
                self._credentials[name] = epoch
                self.forget_failures(name)
        now = time.monotonic()
        if self._awaiting.get(name, (0.0, None))[0] > now:
            return True
        return any(t.get(name, (0, 0.0))[1] > now for t in (self._failures, self._stalls))

    def circuit(self, name: str) -> str:
        now = time.monotonic()
        if self._failures.get(name, (0, 0.0))[1] > now:
            return "pause_echecs"
        if self._stalls.get(name, (0, 0.0))[1] > now:
            return "pause_delai"
        return "ferme"

    def forget_resolutions(self, ident: str | None = None) -> None:
        """Les verdicts d'une version (ou de toutes), sur disque et en mémoire."""
        if ident is None:
            self._private.clear()
            self.db.execute("DELETE FROM resolutions")
            return
        for key in [k for k in self._private if k[0] == ident]:
            del self._private[key]
        self.db.execute("DELETE FROM resolutions WHERE release_id = ?", (ident,))

    def forget_member(self, ident: str) -> None:
        self._links.pop(ident, None)
        self._awaiting.pop(ident, None)

    def forget_failures(self, name: str) -> None:
        self._failures.pop(name, None)
        self._stalls.pop(name, None)
        self._stall_marks.pop(name, None)
        self._awaiting.pop(name, None)

    def answered(self, name: str) -> None:
        """Une vérification nouvelle a abouti : la source n'est plus « lente »."""
        self._stalls.pop(name, None)

    def stalled(self, name: str, since: float | None = None) -> None:
        """Une source qui ne répond pas dans le délai est en panne : après plusieurs
        fois, elle n'est plus appelée le temps d'une pause. Des demandes
        simultanées qui constatent le même incident (commencées avant le dernier
        compté, ``since``) n'en font qu'un."""
        if since is not None and since < self._stall_marks.get(name, 0.0):
            return
        self._stall_marks[name] = time.monotonic()
        log.warning("%s trop lent pour le délai de vérification", name)
        self._failed(name, self._stalls)

    def inspection_budget(self) -> AbstractContextManager[None]:
        """Une vérification ne consulte le débrideur qu'un nombre borné de fois."""
        hub = self.registry.hub
        return operation_budget(hub.max_per_operation if hub else None)

    def known(self, item: Stored) -> bool:
        """Des liens encore valables pour ces identifiants et sous ce profil."""
        cached = self._links.get(item.id)
        instance = self.registry.get(item.release.provider)
        return bool(
            cached
            and instance is not None
            and cached[0] > time.monotonic()
            and cached[2] == self._link_tag(instance, item, instance.secrets())
        )

    def retired(self, item: Stored) -> bool:
        return item.superseded or self._superseded(item.id)

    def _retire(self, item: Stored) -> None:
        item.superseded = True
        self._links.pop(item.id, None)
        supersede(self.db, item.id)

    def _never_compare(self, item: Stored, slots: set[str]) -> None:
        """Deux fichiers au même emplacement : leurs tailles ne prouvent rien, ni
        maintenant ni quand l'un d'eux disparaîtra."""
        for slot in slots:
            self.db.execute(
                "INSERT OR REPLACE INTO observed (release_id, slot, size) VALUES (?, ?, 0)",
                (item.id, slot),
            )

    def changed_file(self, item: Stored, candidate: Candidate, size: int | None) -> bool:
        """L'adresse débloquée désigne-t-elle un fichier d'une autre taille que
        celle constatée auparavant, ou que celle annoncée pour ce seul fichier ?"""
        # Par lien : deux miroirs sans nom peuvent peser différemment.
        if self._changed_size(item, f"remise:{self._key(candidate)}", size):
            return True
        return bool(
            candidate.part is None
            and one_file(item.release)
            and substituted(item.size_ref, size, DECLARED_TOLERANCE)
        )

    def _changed_size(self, item: Stored, slot: str, size: int | None) -> bool:
        """Compare à la taille constatée la première fois au même endroit."""
        if not size:
            return False
        row = self.db.fetchone(
            "SELECT size FROM observed WHERE release_id = ? AND slot = ?", (item.id, slot)
        )
        if row:
            return substituted(row["size"], size)
        self.db.execute(
            "INSERT OR IGNORE INTO observed (release_id, slot, size) VALUES (?, ?, ?)",
            (item.id, slot, size),
        )
        return False

    def _unchanged(self, item: Stored, current: Release, links: list[Candidate]) -> list[Candidate]:
        """Les liens qui mènent encore au fichier de cette release ; aucun si la
        source l'a remplacé, et la release est alors retirée.

        L'URL n'entre pas en compte : un lien temporaire se renouvelle, un miroir
        se remplace. Seule une taille nettement différente fait écarter. Ce qui ne
        peut pas être apparié sans doute d'une réponse à l'autre n'est pas comparé.
        """
        if substituted(item.size_ref, current.size):
            self._retire(item)
            return []
        ambiguous: set[str] = set()  # le diagnostic ne l'écrit pas en base
        for slot_of in (_link_slot, _probe_slot):
            repeated = _repeated([slot_of(c) for c in links])
            self._never_compare(item, repeated)
            ambiguous |= repeated
        kept: list[Candidate] = []
        dropped = False
        for _name, package in split_packages(links):
            changed = False
            for link in package:
                slot = _link_slot(link)
                if slot not in ambiguous and self._changed_size(item, slot, link.size):
                    changed = True
            sizes = [link.size for link in package]
            if one_file(item.release) and all(sizes) and is_complete(package):
                total = sum(sizes)  # type: ignore[arg-type]
                changed |= substituted(item.size_ref, total, DECLARED_TOLERANCE)
            if changed:
                dropped = True
            else:
                kept += package
        # Un pack dont un fichier change n'est plus le même pack.
        if dropped and (not kept or not one_file(item.release)):
            self._retire(item)
            return []
        return kept

    @staticmethod
    def _key(candidate: Candidate) -> str:
        return hashlib.sha256(candidate.url.encode()).hexdigest()[:32]

    def _cache_key(
        self, instance: Instance, candidate: Candidate, media_type: MediaType | None = None
    ) -> str:
        """Tout ce dont dépend un verdict : lien, en-têtes, fournisseur et sa
        politique réseau, réglages de résolution. Rien n'en est lisible en base.
        """
        mark = instance.inspection_key(media_type)
        raw = json.dumps(
            [
                RESOLUTION_FORMAT,
                instance.fingerprint,
                instance.secrets(),
                self.settings_key + self.hosters_key,
                candidate.url,
                sorted(candidate.headers.items()),
                candidate.filename,
                candidate.size,
                candidate.needs_render,
                candidate.expires_at,
            ]
            # Un verdict obtenu avec une clé ou sous un profil ne vaut pas sous
            # un autre ; rien ne change pour les instances sans préqualification.
            + ([candidate.kind, mark] if mark else [])
        )
        return hashlib.sha256(raw.encode()).hexdigest()

    async def other_edition(self, item: Stored, name: str) -> Resolution | None:
        local = (item.media_title,) if item.media_title else ()
        found = contradiction(item.release, unquote(name), local)
        if found == "titre" and self.titles is not None:
            # Titre traduit ou original : les autres titres ne sont demandés qu'ici.
            found = contradiction(item.release, unquote(name), (*local, *await self.titles(item)))
        if not found:
            return None
        return Resolution(state=State.ERROR, detail=f"edition_divergente_{found}")

    async def _still_allowed(self, instance: Instance, result: Resolution) -> bool:
        """Un résultat en cache repasse les contrôles de destination."""
        if not result.url:
            return True
        if result.via:  # posé par le noyau, l'adresse déjà contrôlée
            return instance.hub is not None and bool(result.host)
        policy = self._probe_client(instance).policy
        try:
            if result.state == State.HOSTER_LINK:
                policy.check_url(result.url)
                return is_hoster(result.url, self.hosters)
            await policy.check_destination(result.url)
        except BlockedDestination:
            return False
        return True

    async def resolve(
        self,
        item: Stored,
        candidate: Candidate,
        *,
        fresh: bool = False,
        work: set[str] | None = None,
    ) -> Resolution:
        if item.superseded:
            return Resolution(state=State.ERROR, detail=SUBSTITUTED)
        if refused := await self.other_edition(item, _file_name(candidate)):
            return refused
        instance = self.registry.get(item.release.provider)
        if instance is None:
            return Resolution(state=State.UNAVAILABLE, detail="fournisseur_desactive")
        epoch = instance.secrets()
        key = self._cache_key(instance, candidate, item.release.type)
        offline = _OFFLINE.get()
        if not fresh or offline:
            held = self._private.get((item.id, key))
            if (
                held is not None
                and held[0] > time.monotonic()
                and not _expired(candidate.expires_at)
                and await self._still_allowed(instance, held[1])
            ):
                return held[1]
            row = self.db.fetchone(
                "SELECT payload FROM resolutions WHERE release_id = ? AND link_key = ? "
                "AND expires_at > ?",
                (item.id, key, time.time()),
            )
            if row:
                cached = Resolution.model_validate_json(row["payload"])
                stale = cached.state != State.EXPIRED and (
                    _expired(candidate.expires_at) or _expired(cached.expires_at)
                )
                # Écrit par une version antérieure : les en-têtes manquent.
                stale = stale or (cached.needs_headers and not cached.headers)
                if not stale and await self._still_allowed(instance, cached):
                    return cached
                self.db.execute(
                    "DELETE FROM resolutions WHERE release_id = ? AND link_key = ?",
                    (item.id, key),
                )
        if offline:
            return Resolution(state=State.ERROR, detail="source_en_pause")
        if work is not None:
            work.add(key)
        flight = ("resolve", item.id, key, fresh, self._usage(instance), _SEARCH.get())
        return await self._once(
            flight, lambda: self._obtain(item, instance, candidate, key, epoch, fresh=fresh)
        )

    async def _obtain(
        self,
        item: Stored,
        instance: Instance,
        candidate: Candidate,
        key: str,
        epoch: str,
        *,
        fresh: bool,
    ) -> Resolution:
        """Un appel réel, commun aux demandes simultanées, et son verdict."""
        renders = RenderTrace(label=item.id[:12])
        try:
            result = await self._bounded(
                self._resolve(item, instance, candidate, fresh=fresh),
                instance.timeout * 2,
                renders,
            )
        except InteractionRequired as exc:
            result = Resolution(
                state=State.INTERACTION_REQUIRED, detail=exc.signal.reason, interaction=exc.signal
            )
        except ProviderOperationError as exc:
            self.last_operation[instance.id] = exc.signal.model_dump()
            state = {
                "rate_limited": State.RATE_LIMITED,
                "unauthorized": State.AUTH_REQUIRED,
                "forbidden": State.AUTH_REQUIRED,
                "network": State.UNAVAILABLE,
            }.get(exc.signal.reason, State.ERROR)
            result = Resolution(state=state, detail=exc.signal.reason, operation=exc.signal)
        except Crowded:
            return Resolution(state=State.ERROR, detail=CROWDED)  # rien à retenir
        except asyncio.CancelledError:
            if _ours():
                raise
            result = Resolution(state=State.ERROR, detail="delai_depasse")  # tâche du plugin
        except TimeoutError:
            result = Resolution(state=State.ERROR, detail="delai_depasse")
        except RateLimited:
            result = Resolution(state=State.RATE_LIMITED, detail="limite_de_debit")
        except TooManyRedirects:
            result = Resolution(state=State.ERROR, detail="trop_de_redirections")
        except BlockedDestination:
            result = Resolution(state=State.ERROR, detail="destination_interdite")
        except FetchError:
            result = Resolution(state=State.UNAVAILABLE, detail="erreur_reseau")
        except Exception as exc:
            log.warning("résolution (%s) : %s", instance.id, type(exc).__name__)
            result = Resolution(state=State.ERROR, detail=type(exc).__name__)
        if instance.secrets() != epoch:
            return Resolution(state=State.ERROR, detail="identifiants_modifies")
        if _render_fault(renders) and result.state in (
            State.ERROR,
            State.UNAVAILABLE,
            State.EXTERNAL,
        ):
            result = result.model_copy(update={"detail": RENDER_DOWN})  # à revoir sous peu
        if result.state in (State.HOSTER_LINK, State.PLAYABLE_HTTP, State.PLAYABLE_HLS):
            if not result.url or not await self._still_allowed(instance, result):
                result = Resolution(state=State.ERROR, detail="destination_interdite")
        if result.url:  # la destination peut révéler un autre fichier
            path = urlsplit(result.url).path.rsplit("/", 1)[-1]
            result = await self.other_edition(item, path) or result
        if result.url and candidate.expires_at:  # le lien borne tout verdict sur lui
            expiry = min(candidate.expires_at, result.expires_at or candidate.expires_at)
            result = result.model_copy(update={"expires_at": expiry})
        if result.state == State.PLAYABLE_HTTP and self._changed_size(
            item, _probe_slot(candidate), result.size
        ):
            self._retire(item)
            return Resolution(state=State.ERROR, detail=SUBSTITUTED)
        self.stats.setdefault(instance.id, Counter())[result.state.value] += 1
        log.info(
            "résolution %s édition=%s phase=%s : %s (%s)",
            instance.id,
            item.id[:12],
            "recherche" if _SEARCH.get() else "remise",
            result.state.value,
            result.detail or "-",
        )
        if result.state == State.INTERACTION_REQUIRED or result.operation is not None:
            return result  # no persistent refusal, never an empty result
        if result.state == State.ERROR and result.detail in UNRETAINED:
            # Notre délai/budget d'inspection, pas l'état du lien : rien à retenir.
            return result
        if result.via:  # un lien virtuel n'est jamais écrit sur le disque
            if len(self._private) > 2000:
                self._private.clear()
            held_for = min(self.ttl, PRIVATE_SECONDS)
            self._private[(item.id, key)] = (time.monotonic() + held_for, result)
            return result
        ttl = self.ttl
        if result.state not in (State.PLAYABLE_HTTP, State.PLAYABLE_HLS, State.HOSTER_LINK):
            passing = result.state in (State.ERROR, State.RATE_LIMITED)
            ttl = 60 if passing or result.detail in TRANSIENT else 600
        expires = time.time() + ttl
        if result.expires_at:
            expires = min(expires, result.expires_at - EXPIRY_MARGIN)
        if _private_address(result):
            # Adresse à paramètres, en-têtes : en mémoire, jamais sur disque.
            if len(self._private) > 2000:
                self._private.clear()
            self._private[(item.id, key)] = (time.monotonic() + expires - time.time(), result)
            return result
        self.db.execute(
            "INSERT OR REPLACE INTO resolutions (release_id, link_key, payload, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (item.id, key, result.model_dump_json(), expires),
        )
        return result

    async def _resolve(
        self, item: Stored, instance: Instance, candidate: Candidate, *, fresh: bool = False
    ) -> Resolution:
        if _expired(candidate.expires_at):
            return Resolution(state=State.EXPIRED, detail="url_temporaire_expiree")
        intent: InspectionIntent = "search" if _SEARCH.get() else "grab"
        async with instance.inspecting(
            intent, instance.timeout * 0.9, item.release.type
        ) as inspected:
            unwrapped = await instance.provider.resolve(item.release, candidate)
        if isinstance(unwrapped, Resolution):
            if (
                inspected is not None
                and inspected.incomplete()
                and unwrapped.state not in (State.HOSTER_LINK, State.PLAYABLE_HTTP)
            ):
                # Refus faute d'avoir pu vérifier : à revoir, jamais retenu.
                return Resolution(state=State.ERROR, detail="erreur_inspection")
            # Seul le noyau désigne un lien virtuel.
            update: dict = {"via": "", "host": "", "filename": ""}
            if unwrapped.needs_headers or unwrapped.headers:
                update["needs_headers"] = True
                update["headers"] = unwrapped.headers or dict(candidate.headers)
            return unwrapped.model_copy(update=update)
        if unwrapped.kind == "redirector":
            # À la remise et à la lecture, un nouvel appel ; en recherche, le
            # constat récent suffit.
            reuse = _SEARCH.get() or not fresh
            return await self._redirected(item, instance, unwrapped, intent, reuse=reuse)
        return await self._follow(instance, unwrapped)

    async def _redirected(
        self,
        item: Stored,
        instance: Instance,
        candidate: Candidate,
        intent: InspectionIntent,
        *,
        reuse: bool,
    ) -> Resolution:
        """Une page intermédiaire désignée par le plugin, lue par l'API officielle
        du débrideur : ni suivie, ni rendue. Rien n'est débloqué ni envoyé."""
        private: dict[str, PrivateLink] = {}
        session = instance.inspection_session(
            intent,
            instance.timeout * 0.9,
            private=private,
            reuse=reuse,
            media_type=item.release.type,
        )
        if session is None:
            return Resolution(state=State.UNAVAILABLE, detail="inspection_non_autorisee")
        package = candidate.package
        try:
            source = DebridSource(
                release_ref=item.release.ref[:512],
                origin_ref=package[:512] or self._key(candidate),
                kind="redirector",
                url=candidate.url,
                package=package[:256] or ("paquet" if candidate.part else ""),
                part=candidate.part if candidate.parts_total else None,
                parts_total=candidate.parts_total if candidate.part else None,
            )
        except ValueError:
            return Resolution(state=State.ERROR, detail="reference_invalide")
        try:
            found = await session.inspect(source, intent=intent)
        finally:
            await session.close()
        if found.state != "ready":
            state, detail = _INSPECTION_VERDICTS.get(
                found.state, (State.ERROR, "erreur_inspection")
            )
            return Resolution(state=state, detail=detail)
        link = await self._chosen(item, candidate, found, private)
        if isinstance(link, Resolution):
            return link
        chosen, size = link
        # Ce miroir seul est écarté : un autre peut encore servir l'édition.
        slot = f"page:{self._key(candidate)}"
        if self._changed_size(item, slot, size) or (
            candidate.part is None
            and one_file(item.release)
            and substituted(item.size_ref, size, DECLARED_TOLERANCE)
        ):
            return Resolution(state=State.UNAVAILABLE, detail="taille_differente")
        return Resolution(
            state=State.HOSTER_LINK,
            url=chosen.url,
            size=size or candidate.size,
            expires_at=candidate.expires_at,
            via=DEBRIDER,
            host=chosen.host,
            filename=chosen.filename,
        )

    async def _chosen(
        self,
        item: Stored,
        candidate: Candidate,
        found: Inspection,
        private: dict[str, PrivateLink],
    ) -> tuple[PrivateLink, int | None] | Resolution:
        """Le seul fichier de la page qui est cette édition ; sinon un refus."""
        files = [f for f in found.files if f.available and f.opaque_id in private]
        if candidate.filename:
            wanted = candidate.filename.casefold()
            files = [f for f in files if f.filename.casefold() == wanted]
        matching = []
        refusal = None
        for file in files:
            name = file.filename.casefold()
            if "sample" in name and "sample" not in item.release.name.casefold():
                continue
            if other := await self.other_edition(item, file.filename):
                refusal = other
                continue
            if wrong := _wrong_volume(file.filename, candidate.part):
                refusal = Resolution(state=State.UNAVAILABLE, detail=wrong)
                continue
            matching.append(file)
        if len(matching) == 1:
            return private[matching[0].opaque_id], matching[0].size
        if not matching and refusal is not None:
            return refusal
        return Resolution(
            state=State.UNAVAILABLE,
            detail="fichier_ambigu" if matching else "fichier_introuvable",
        )

    async def _follow(self, instance: Instance, candidate: Candidate) -> Resolution:
        url, headers = candidate.url, dict(candidate.headers)
        seen: set[str] = set()
        rendered = False
        client = self._probe_client(instance)
        for _hop in range(MAX_HOPS + 1):
            if is_hoster(url, self.hosters):
                return Resolution(
                    state=State.HOSTER_LINK,
                    url=url,
                    size=candidate.size,
                    expires_at=candidate.expires_at,
                )
            if url in seen:
                return Resolution(state=State.ERROR, detail="boucle")
            seen.add(url)
            client.clear_cookies()
            response = await client.get(
                url,
                headers={**headers, "Range": f"bytes=0-{PROBE_BYTES - 1}"},
                max_bytes=PROBE_BYTES,
                truncate=True,
            )
            if response.status == 416:
                response = await client.get(
                    url, headers=headers, max_bytes=PROBE_BYTES, truncate=True
                )
            if response.url != url:
                if origin(response.url) != origin(url):
                    # Jamais de secret vers une autre origine ; ce que le client
                    # y a tout de même envoyé reste nécessaire au lecteur.
                    headers = {
                        k: v for k, v in headers.items() if k.lower() in _KEPT_ACROSS_ORIGINS
                    }
                url = response.url
                if is_hoster(url, self.hosters):
                    continue
            html = None
            page = None
            if _looks_like_html(response):
                page = await client.get(url, headers=headers, max_bytes=PAGE_BYTES, truncate=True)
                if origin(page.url) != origin(url):
                    headers = {}
                url, html = page.url, page.text()
            verdict = analyze_page(html, url, self.hosters) if html is not None else None
            if verdict and verdict.state == State.INTERACTION_REQUIRED:
                return Resolution(state=verdict.state, detail=verdict.detail)
            failure = self._status_failure(response.status)
            if failure:
                return Resolution(state=failure, detail=f"http_{response.status}")
            if verdict is None:
                return self._classify_media(response, url, candidate, headers)
            if verdict.follow:
                if origin(verdict.follow) != origin(url):
                    headers = {}
                url = verdict.follow
                continue
            wants_render = not rendered and (verdict.needs_javascript or candidate.needs_render)
            renderer = instance.renderer
            if wants_render and renderer is not None and not renderer.allows(url):
                renderer.note_refusal(url)
            elif wants_render and renderer is not None and page is not None:
                rendered = True
                if not headers and (page.truncated or not page.anonymous_get):
                    client.clear_cookies()  # le navigateur n'en aura aucun
                    page = await client.get(url, max_bytes=MAX_HTML, truncate=True)
                result = await renderer.render(page)
                if result.failure == RenderFailure.HUMAN_VERIFICATION:
                    return Resolution(
                        state=State.INTERACTION_REQUIRED, detail="verification_humaine"
                    )
                if result.ok and result.final_url:
                    after = analyze_page(result.text(), result.final_url, self.hosters)
                    if after.follow:
                        url, headers = after.follow, {}
                        continue
                    return Resolution(state=after.state or State.EXTERNAL, detail=after.detail)
                if result.failure not in (
                    None,
                    RenderFailure.DISABLED,
                    RenderFailure.INSTANCE_DENIED,
                ):
                    signal = OperationSignal(
                        stage="resolve",
                        reason="render_failed",
                        http_status=result.source_status,
                        render_failure=result.failure,
                        retry_after=result.retry_after,
                    )
                    self.last_operation[instance.id] = signal.model_dump(mode="json")
                    # La page reste ce qu'elle était ; rien n'est retenu.
                    state = State.EXTERNAL
                    if result.failure == RenderFailure.RATE_LIMITED:
                        state = State.RATE_LIMITED
                    return Resolution(
                        state=state, url=url, detail="render_failed", operation=signal
                    )
            return Resolution(state=verdict.state or State.EXTERNAL, url=url, detail=verdict.detail)
        return Resolution(state=State.ERROR, detail="trop_de_redirections")

    @staticmethod
    def _status_failure(status: int) -> State | None:
        if status in (200, 206):
            return None
        return {
            401: State.AUTH_REQUIRED,
            403: State.AUTH_REQUIRED,
            402: State.PREMIUM_REQUIRED,
            404: State.UNAVAILABLE,
            410: State.EXPIRED,
            429: State.RATE_LIMITED,
        }.get(status, State.UNAVAILABLE)

    @staticmethod
    def _classify_media(
        response: Fetched, url: str, candidate: Candidate, headers: dict[str, str]
    ) -> Resolution:
        body, kind = response.body, response.content_type
        media = Resolution(
            state=State.PLAYABLE_HTTP,
            url=url,
            content_type=kind or None,
            expires_at=candidate.expires_at,
            needs_headers=bool(headers),
            headers=dict(headers),
        )
        if "mpegurl" in kind or body.startswith(b"#EXTM3U"):
            if body.startswith(b"#EXTM3U"):
                return media.model_copy(update={"state": State.PLAYABLE_HLS})
            return Resolution(state=State.ERROR, detail="playlist_invalide")
        if body and (magic_is_video(body) or kind.startswith("video/")):
            return media.model_copy(update={"size": _total_size(response) or candidate.size})
        return Resolution(state=State.UNAVAILABLE, detail="contenu_non_video")

    # -- versions ---------------------------------------------------------

    async def qualify(
        self,
        members: list[Stored],
        states: frozenset[State],
        *,
        fresh: bool = False,
        resumes: dict[str, InteractionResume] | None = None,
        accept: Accept | None = None,
    ) -> Qualification:
        """Conditionnements complets dont tous les liens sont dans ``states``.

        Les miroirs d'une même édition sont essayés l'un après l'autre ; une
        partie manquante écarte le conditionnement entier.
        """
        result = Qualification(resumes=resumes or {})
        for member in members:
            # La réponse d'une validation est à usage unique ; elle ne doit pas
            # devenir un verdict partagé avant le contrôle de génération.
            worker = self.observer() if member.id in result.resumes else self
            await worker.verify(member, states, result, fresh=fresh)
        if accept is not None:
            restrict(result, accept)
        # Retirée pendant la vérification : plus rien d'elle n'est utilisable.
        result.packages = [p for p in result.packages if not self.retired(p.member)]
        return result

    async def verify(
        self,
        member: Stored,
        states: frozenset[State],
        result: Qualification,
        *,
        fresh: bool = False,
        offline: bool = False,
    ) -> None:
        """Vérifie une version ; ``offline`` : avec les seuls verdicts connus."""
        token = _OFFLINE.set(offline)
        try:
            await self._qualify_member(member, states, fresh, result)
        except Exception as exc:  # une source défaillante n'emporte pas les autres
            log.warning("release %s écartée (%s)", member.id[:8], type(exc).__name__)
            result.excluded["erreur"] += 1
            result.failed = True
        finally:
            _OFFLINE.reset(token)

    def _superseded(self, ident: str) -> bool:
        """Retirée par une autre demande, qui travaille sur sa propre copie."""
        row = self.db.fetchone("SELECT superseded FROM releases WHERE id = ?", (ident,))
        return bool(row and row["superseded"])

    async def _qualify_member(
        self, member: Stored, states: frozenset[State], fresh: bool, result: Qualification
    ) -> None:
        failed: set[str] = set()
        links = await self.candidates(
            member,
            fresh=fresh,
            work=result.work,
            failed=failed,
            interactions=result.interactions,
            resume=result.resumes.get(member.id),
        )
        if member.id in self._unverified:
            result.transient = True
        if member.id in result.interactions:
            result.excluded[State.INTERACTION_REQUIRED.value] += 1
            result.transient = True
        elif not links and not failed:  # la source répond, sans rien à proposer
            result.excluded["aucun_lien"] += 1
        refreshed = False
        for name, candidates in split_packages(links)[:MAX_PACKAGES]:
            if not is_complete(candidates):
                result.excluded["incomplet"] += len(candidates)
                continue
            resolutions: list[Resolution] = []
            complete = True
            for candidate in candidates:
                attempt: set[str] = set()
                resolution = await self.resolve(member, candidate, fresh=fresh, work=attempt)
                result.work |= attempt
                # Un verdict « expiré » déjà en cache ne rappelle pas la source.
                if (
                    resolution.state == State.EXPIRED
                    and attempt
                    and not refreshed
                    and member.id not in result.resumes
                ):
                    refreshed = True  # une seule nouvelle tentative auprès de la source
                    renewed = await self.candidates(
                        member,
                        fresh=True,
                        work=result.work,
                        failed=failed,
                        interactions=result.interactions,
                    )
                    for other in dict(split_packages(renewed)).get(name, []):
                        if (other.part, other.filename) == (candidate.part, candidate.filename):
                            candidate = other
                            resolution = await self.resolve(
                                member, other, fresh=True, work=result.work
                            )
                            break
                result.verdicts.setdefault(member.release.provider, Counter())[
                    resolution.state.value
                ] += 1
                if resolution.detail == "source_en_pause":
                    result.unknown = True
                if resolution.state == State.INTERACTION_REQUIRED:
                    result.interactions[member.id] = resolution.interaction or InteractionSignal(
                        stage="resolve", reason="human_verification"
                    )
                if resolution.state not in states:
                    result.excluded[resolution.state.value] += 1
                    if resolution.detail == CROWDED:
                        failed.add(member.id)
                    if (
                        resolution.state in (State.RATE_LIMITED, State.INTERACTION_REQUIRED)
                        or resolution.detail in TRANSIENT
                        or resolution.operation is not None
                    ):
                        result.transient = True
                    complete = False
                    break
                resolutions.append(resolution)
            if complete and resolutions:
                result.packages.append(Package(member, name, candidates, resolutions))
        if failed:
            result.excluded["source_en_echec"] += 1
            result.failed = True
