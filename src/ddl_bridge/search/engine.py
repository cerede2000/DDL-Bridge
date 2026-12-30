"""Moteur unique : interrogation fédérée, index local, cache et déduplication."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, fields, replace

from ddl_bridge.aio import CANCEL_GRACE, Flights
from ddl_bridge.db.database import Database
from ddl_bridge.integrations.debrid_service import CountingSession, profile_allows
from ddl_bridge.net.http import observe
from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.profiles import Profile
from ddl_bridge.providers.registry import Instance, ProviderRegistry
from ddl_bridge.resolve.renderer import RenderTrace, Verdict, rendering
from ddl_bridge.sdk import (
    InteractionRequired,
    InteractionResume,
    InteractionSignal,
    MediaType,
    ProviderOperationError,
    Release,
    SearchOutcome,
    SearchQuery,
    release_identity,
    substituted,
)
from ddl_bridge.search.health import CircuitBreaker, Ticket, classify, failed_only, feed
from ddl_bridge.search.matching import reject_reason
from ddl_bridge.search.metrics import Metrics
from ddl_bridge.search.provider_cache import (
    CACHE_FORMAT,
    MAX_VARIANTS,
    ProviderCache,
    provider_key,
)
from ddl_bridge.search.ranking import default_order, preference

log = logging.getLogger("ddl_bridge.search")
MAX_PREVIEWS = 100  # réponses de diagnostic gardées en mémoire
# Chaque source s'arrête d'elle-même à son délai ; l'échéance commune vient après.
DEADLINE_GRACE = 0.5
SOURCE_GRACE = 0.2  # temps laissé à un appel interrompu, avant l'échéance commune


@dataclass
class Stored:
    id: str
    release: Release
    media_title: str | None
    first_seen: float
    size_ref: int | None = None  # taille vue en premier : elle fait foi
    superseded: bool = False  # la source a changé de fichier depuis

    @property
    def published(self) -> float:
        """Date de publication connue, sinon date réelle de découverte."""
        if self.release.published_at:
            return self.release.published_at.timestamp()
        return self.first_seen


@dataclass
class Group:
    """Une version et ses alternatives chez d'autres fournisseurs."""

    primary: Stored
    alternates: list[Stored] = field(default_factory=list)

    @property
    def members(self) -> list[Stored]:
        return [self.primary, *self.alternates]


@dataclass
class ProviderReport:
    provider: str
    ok: bool
    found: int = 0
    kept: int = 0
    duration_ms: int = 0
    error: str = ""
    rejected: dict[str, int] = field(default_factory=dict)
    cached: bool = False
    error_kind: str = ""  # timeout, network, server, auth, forbidden, rate_limited…
    retry_after: float | None = None
    interaction: dict | None = None
    language: str = ""  # langue de recherche effective de la source
    queries: list[str] = field(default_factory=list)  # titres demandés, dans l'ordre
    operation: dict | None = None
    inspection: dict[str, int] = field(default_factory=dict)  # constats de préqualification

    @property
    def status(self) -> str:
        if not self.ok:
            return {
                "delai_depasse": "timeout",
                "delai_global_depasse": "timeout",
                "resultat_partiel": "partial",
                "verification_required": "verification_required",
                "circuit_ouvert": "circuit_open",
            }.get(self.error, "error")
        if not self.found:
            return "empty"
        return "ok" if self.kept else "filtered"

    def public(self) -> dict:
        return {**asdict(self), "status": self.status}


_NO_RETRY = frozenset({401, 403, 429})


def _refused(exchanges: list) -> bool:
    """Un refus, ou une erreur serveur qu'aucun essai suivant n'a rattrapée."""
    if any(e.status in _NO_RETRY for e in exchanges):
        return True
    failed = [i for i, e in enumerate(exchanges) if e.status >= 500]
    return bool(failed) and not any(200 <= e.status < 300 for e in exchanges[failed[-1] + 1 :])


_REPORT_FIELDS = frozenset(f.name for f in fields(ProviderReport))


@dataclass
class ProviderResult:
    """Réponse d'une source à une question, avant tout filtre de profil."""

    items: list[Stored]
    report: ProviderReport
    key: str = ""


@dataclass
class SearchResult:
    groups: list[Group]
    reports: list[ProviderReport] = field(default_factory=list)
    cached: bool = False
    partial: bool = False


def _same_work(a: Release, b: Release) -> bool:
    """Faux si l'année, un identifiant ou la taille connus des deux côtés
    diffèrent : ce ne sont alors pas des miroirs d'un même fichier.
    """
    if a.provider == b.provider and a.ref != b.ref:
        return False  # deux références distinctes ne sont pas un miroir prouvé
    if substituted(a.size, b.size):
        return False
    pairs = ((a.year, b.year), (a.imdb_id, b.imdb_id), (a.tmdb_id, b.tmdb_id))
    return all(x is None or y is None or x == y for x, y in pairs)


def group_releases(releases: list[Stored]) -> list[Group]:
    groups: dict[tuple, list[Group]] = {}
    for item in releases:
        r = item.release
        key = (
            r.type,
            r.season,
            r.episodes,
            r.resolution,
            r.source,
            r.video_codec,
            r.audio_codec,
            r.hdr,
            (r.group or "").lower(),
            tuple(sorted(r.languages)),
            normalize_title(r.name),
        )
        bucket = groups.setdefault(key, [])
        for group in bucket:
            if all(_same_work(r, member.release) for member in group.members):
                group.alternates.append(item)
                break
        else:
            bucket.append(Group(item))
    return [group for bucket in groups.values() for group in bucket]


def without_ambiguity(releases: list[Release]) -> tuple[list[Release], int, int]:
    """Écarte les identités sous lesquelles un fournisseur annonce deux choses :
    rien ne dirait à laquelle appartiennent les liens demandés ensuite.
    """
    seen: dict[str, str] = {}
    works: dict[tuple[str, str], object] = {}
    refused: set[str] = set()
    for release in releases:
        identity = release_identity(release)
        content = release.model_dump_json(exclude={"imdb_id", "tmdb_id", "published_at"})
        if seen.setdefault(identity, content) != content:
            refused.add(identity)
        for name, value in (("imdb", release.imdb_id), ("tmdb", release.tmdb_id)):
            if value and works.setdefault((identity, name), value) != value:
                refused.add(identity)
    kept: dict[str, Release] = {}
    ambiguous = duplicates = 0
    for release in releases:
        identity = release_identity(release)
        if identity in refused:
            ambiguous += 1
        elif identity in kept:
            duplicates += 1
            old = kept[identity]
            kept[identity] = old.model_copy(
                update={
                    "imdb_id": old.imdb_id or release.imdb_id,
                    "tmdb_id": old.tmdb_id or release.tmdb_id,
                    "published_at": old.published_at or release.published_at,
                }
            )
        else:
            kept[identity] = release
    return list(kept.values()), ambiguous, duplicates


# Ce que la source a opposé à un rendu, du plus significatif au moins.
_SOURCE_REFUSALS = (
    (Verdict.INTERACTION_REQUIRED, "verification_required", "verification_required"),
    (Verdict.AUTH_REQUIRED, "reponse_en_erreur", "auth"),
    (Verdict.FORBIDDEN, "reponse_en_erreur", "forbidden"),
    (Verdict.RATE_LIMITED, "reponse_en_erreur", "rate_limited"),
)


# Échecs que les échanges de la source expliquent déjà : un rendu ne les efface pas.
_SOURCE_KINDS = frozenset({"auth", "forbidden", "rate_limited", "network", "server", "blocked"})


def _account_rendering(
    report: ProviderReport, renders: RenderTrace, failed: bool, found: bool
) -> None:
    """Un rendu qui n'a pas abouti n'est jamais une absence de résultat, et une
    panne du service de rendu n'est pas celle de la source.
    """
    statuses = renders.statuses()
    if report.operation and report.operation["reason"] != "render_failed":
        return  # la source a donné sa propre raison
    if renders.interrupted:
        statuses.add(Verdict.TIMEOUT)
    if not statuses or report.error == "verification_required":
        return
    source = renders.source_statuses()
    human = Verdict.INTERACTION_REQUIRED in source
    signal = InteractionSignal(stage="search", reason="human_verification").model_dump()
    if found and not failed:
        if statuses <= {Verdict.DISABLED, Verdict.NOT_ALLOWED}:
            return  # la source s'est débrouillée autrement
        report.ok, report.error, report.error_kind = False, "resultat_partiel", "partial"
        if human:
            report.interaction = signal
        return
    if report.error_kind in _SOURCE_KINDS:
        return
    for status, error, kind in _SOURCE_REFUSALS:
        if status in source:
            report.ok, report.error, report.error_kind = False, error, kind
            if status is Verdict.INTERACTION_REQUIRED:
                report.interaction = signal
            if status is Verdict.RATE_LIMITED:
                report.retry_after = renders.retry_after or report.retry_after
            return
    if Verdict.ERROR in source and not renders.service_statuses():
        # La demande directe de la page a échoué : c'est la source.
        if report.ok:
            report.ok, report.error, report.error_kind = False, "reponse_en_erreur", "network"
        return
    refused = statuses <= {Verdict.DISABLED, Verdict.NOT_ALLOWED}
    report.ok, report.error_kind = False, "renderer"
    report.error = "rendu_refuse" if refused else "rendu_indisponible"


def _account_inspection(report: ProviderReport, session: CountingSession | None) -> None:
    """Un fichier qui n'a pas pu être vérifié n'est pas un résultat vide : le
    bilan est partiel, sans que la source en soit tenue pour fautive."""
    if session is None or not session.seen:
        return
    report.inspection = dict(session.seen)
    if not session.incomplete():
        return
    if report.ok or report.error_kind == "partial":
        report.ok, report.error, report.error_kind = False, "resultat_partiel", "partial"
        report.retry_after = session.retry_after


def localized_queries(instance: Instance, query: SearchQuery) -> list[SearchQuery]:
    """La question telle que cette source la reçoit, suivie de ses replis quand
    elle sait chercher un titre demandé.
    """
    media = query.media
    if media is not None:
        preferred = media.localized_title(instance.search_language)
        if preferred and preferred not in media.all_titles():
            media = media.model_copy(update={"titles": (*media.titles, preferred)})
    asked = query.model_copy(update={"media": media, "language": instance.search_language})
    if not instance.search_titles:
        return [asked]
    titles = asked.titles_by_preference()[:MAX_VARIANTS]
    if media is not None:
        # Ce qui est demandé doit aussi être reconnu dans les réponses.
        extra = tuple(t for t in titles if t not in media.all_titles())
        if extra:
            media = media.model_copy(update={"titles": (*media.titles, *extra)})
            asked = asked.model_copy(update={"media": media})
    return [asked.model_copy(update={"search_title": t}) for t in titles] or [asked]


def _detached(items: list[Stored]) -> list[Stored]:
    """Des copies : la vérification marque ``superseded`` sur l'objet qu'elle
    reçoit, et ce qui est gardé ou partagé ne doit pas en hériter. La release,
    jamais modifiée en place, reste commune."""
    return [copy.copy(item) for item in items]


def supersede(db: Database, release_id: str) -> None:
    """La source a changé de fichier : cette release ne désigne plus rien.

    Les recherches en cache sont oubliées pour que la suivante interroge la source.
    """
    db.execute("UPDATE releases SET superseded = 1 WHERE id = ?", (release_id,))
    db.execute("DELETE FROM observed WHERE release_id = ?", (release_id,))
    pattern = f'%"{release_id}"%'
    db.execute("DELETE FROM search_cache WHERE release_ids LIKE ?", (pattern,))
    db.execute("DELETE FROM provider_cache WHERE release_ids LIKE ?", (pattern,))
    log.warning("release %s : fichier substitué par la source", release_id[:8])


def quality_order(group: Group, profile: Profile | None = None) -> tuple:
    """Saison et épisode d'abord, puis les préférences du profil, puis l'ordre
    historique."""
    r = group.primary.release
    return (
        r.season or 0,
        r.episodes,
        preference(profile, r) if profile else (),
        *(() if profile and profile.default_ranking == "neutral" else default_order(r)),
        group.primary.id,  # ordre stable d'une page à l'autre
    )


class SearchEngine:
    def __init__(
        self,
        db: Database,
        registry: ProviderRegistry,
        *,
        budget: float = 8.0,
        ttl_positive: int = 900,
        ttl_negative: int = 120,
        ttl_partial: int = 60,
        ttl_error: int | None = None,
        rss_refresh: int = 900,
        max_entries: int = 5000,
        breaker: CircuitBreaker | None = None,
        metrics: Metrics | None = None,
    ) -> None:
        self.db = db
        self.registry = registry
        self.budget = budget
        self.ttl_positive = ttl_positive
        self.ttl_negative = ttl_negative
        self.ttl_partial = ttl_partial
        self.ttl_error = ttl_partial if ttl_error is None else ttl_error
        self.rss_refresh = rss_refresh
        self.cache = ProviderCache(db, max_entries)
        self.breaker = breaker or CircuitBreaker()
        self.metrics = metrics or Metrics()
        self.last_reports: dict[str, ProviderReport] = {}
        self._flights: Flights[ProviderResult] = Flights()
        self._secrets: dict[str, str] = {}  # source → secrets vus en dernier
        # Réponses obtenues pour un diagnostic : en mémoire, jamais dans l'index.
        self._previews: dict[str, tuple[float, list[Stored], ProviderReport]] = {}

    # -- index -----------------------------------------------------------

    def store(self, release: Release, media_title: str | None = None) -> Stored:
        base = release_identity(release)
        identity, revision = self._revision(base, release.size)
        now = time.time()
        self.db.execute(
            "INSERT INTO releases (id, provider, media_type, norm_title, year, imdb_id, tmdb_id, "
            "season, payload, media_title, first_seen, last_seen, base_id, revision, size_ref) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload, "
            "media_title = COALESCE(excluded.media_title, releases.media_title), "
            "imdb_id = COALESCE(excluded.imdb_id, releases.imdb_id), "
            "tmdb_id = COALESCE(excluded.tmdb_id, releases.tmdb_id), "
            "size_ref = COALESCE(releases.size_ref, excluded.size_ref), "
            "base_id = excluded.base_id, last_seen = excluded.last_seen",
            (
                identity,
                release.provider,
                release.type,
                normalize_title(release.title),
                release.year,
                release.imdb_id,
                release.tmdb_id,
                release.season,
                release.model_dump_json(),
                media_title,
                now,
                now,
                base,
                revision,
                release.size,
            ),
        )
        return self.load(identity)  # type: ignore[return-value]

    def preview(self, release: Release, media_title: str | None = None) -> Stored:
        """Ce que ``store`` donnerait, sans rien écrire : ni publication dans le
        flux, ni retrait d'une édition connue.
        """
        identity, _ = self._revision(release_identity(release), release.size, retire=False)
        known = self.load(identity)
        if known is None:
            return Stored(identity, release, media_title, time.time(), release.size)
        learned = {
            key: getattr(known.release, key)
            for key in ("imdb_id", "tmdb_id")
            if getattr(known.release, key) and not getattr(release, key)
        }
        return replace(
            known,
            release=release.model_copy(update=learned),
            media_title=media_title or known.media_title,
        )

    def _revision(self, base: str, size: int | None, *, retire: bool = True) -> tuple[str, int]:
        """L'identifiant courant de cette édition : le même tant que le fichier
        ne change pas, un nouveau après une substitution. Un identifiant retiré
        ne reprend jamais vie.
        """
        rows = self.db.fetchall(
            # Une ligne écrite par l'ancienne version n'a pas de taille de référence.
            "SELECT id, revision, superseded, "
            "COALESCE(size_ref, json_extract(payload, '$.size')) AS size_ref FROM releases "
            "WHERE base_id = ? OR id = ? ORDER BY revision DESC",
            (base, base),
        )
        for row in rows:
            if row["superseded"]:
                continue
            if not substituted(row["size_ref"], size):
                return row["id"], row["revision"]
            if retire:
                supersede(self.db, row["id"])
        if not rows:
            return base, 0
        revision = rows[0]["revision"] + 1
        return hashlib.sha256(f"{base}\x1f{revision}".encode()).hexdigest()[:32], revision

    def load(self, identity: str) -> Stored | None:
        row = self.db.fetchone(
            "SELECT id, payload, media_title, first_seen, imdb_id, tmdb_id, size_ref, superseded "
            "FROM releases WHERE id = ?",
            (identity,),
        )
        return self._stored(row) if row else None

    @staticmethod
    def _stored(row) -> Stored:
        release = Release.model_validate_json(row["payload"])
        # Identifiants appris d'une recherche antérieure (jamais contradictoires).
        updates = {
            key: row[key]
            for key in ("imdb_id", "tmdb_id")
            if row[key] and not getattr(release, key)
        }
        if updates:
            release = release.model_copy(update=updates)
        return Stored(
            row["id"],
            release,
            row["media_title"],
            row["first_seen"],
            row["size_ref"] or release.size,
            bool(row["superseded"]),
        )

    # -- interrogation ---------------------------------------------------

    async def _ask(
        self,
        instance: Instance,
        call: Callable[[Instance], Awaitable],
        circuit: str,
        ticket: Ticket,
        *,
        publish: bool = True,
        variants: list[SearchQuery] | None = None,
        search: Callable[[SearchQuery], Awaitable] | None = None,
    ) -> tuple[list[Release], ProviderReport]:
        """Un appel à la source, borné, et son bilan. Le coupe-circuit apprend
        le résultat ; il doit avoir été consulté par l'appelant.
        """
        started = time.monotonic()
        report = ProviderReport(instance.id, ok=True, language=instance.search_language)
        releases: list[Release] = []
        failure: BaseException | None = None
        judged = False
        limit = min(instance.timeout, self.budget)
        inspected = None
        try:
            with observe() as exchanges, rendering(started + limit) as renders:
                try:
                    # La préqualification s'arrête avant le délai de la source,
                    # pour qu'elle rende un résultat partiel plutôt que rien.
                    async with instance.inspecting("search", limit * 0.9) as inspected:
                        pending = (
                            self._with_fallbacks(search, variants, exchanges, renders, report)
                            if variants and search
                            else call(instance)
                        )
                        raw = await self._limited(pending, limit)
                    if isinstance(raw, SearchOutcome):
                        if raw.status == "verification_required":
                            report.ok, report.error = False, "verification_required"
                            report.error_kind = "verification_required"
                            if raw.interaction:
                                report.interaction = raw.interaction.model_dump()
                                report.error_kind = {
                                    "human_verification": "verification_required",
                                    "session_expired": "session_expired",
                                    "authentication_required": "auth",
                                }[raw.interaction.reason]
                            raw = []
                        else:
                            if raw.status == "partial":
                                report.ok, report.error = False, "resultat_partiel"
                                report.error_kind = "partial"
                            raw = raw.releases
                    releases = [r.model_copy(update={"provider": instance.id}) for r in raw]
                    report.found = len(releases)
                    releases, ambiguous, duplicates = without_ambiguity(releases)
                    if duplicates:
                        report.rejected["doublon_exact"] = duplicates
                    if ambiguous:
                        report.rejected["ambigu"] = ambiguous
                        log.warning("fournisseur %s : %d éditions ambiguës", instance.id, ambiguous)
                except InteractionRequired as exc:
                    report.ok, report.error = False, "verification_required"
                    report.error_kind = {
                        "human_verification": "verification_required",
                        "session_expired": "session_expired",
                        "authentication_required": "auth",
                    }[exc.signal.reason]
                    report.interaction = exc.signal.model_dump()
                except ProviderOperationError as exc:
                    signal = exc.signal
                    report.ok, report.error = False, signal.reason
                    report.error_kind = "auth" if signal.reason == "unauthorized" else signal.reason
                    report.retry_after = signal.retry_after
                    report.operation = signal.model_dump()
                except TimeoutError as exc:
                    failure = exc
                    report.ok, report.error = False, "delai_depasse"
                except Exception as exc:
                    failure = exc
                    report.ok, report.error = False, type(exc).__name__
                    log.warning("fournisseur %s : %s", instance.id, type(exc).__name__)
            report.duration_ms = int((time.monotonic() - started) * 1000)
            if failure is not None:
                report.error_kind, report.retry_after = classify(failure, exchanges)
            elif report.ok and not releases and (kind := failed_only(exchanges)):
                # La source a rendu une liste vide sans qu'aucun échange aboutisse.
                report.ok, report.error, report.error_kind = False, "reponse_en_erreur", kind
                report.retry_after = exchanges[-1].retry_after
            _account_rendering(report, renders, failure is not None, bool(releases))
            _account_inspection(report, inspected)
            if isinstance(failure, TimeoutError):
                log.warning(
                    "fournisseur %s : délai de recherche dépassé (%dms)",
                    instance.id,
                    report.duration_ms,
                )
            answered = any(e.status < 400 for e in exchanges)
            self._judge(circuit, ticket, report, bool(releases), answered, publish)
            judged = True
        finally:
            if not judged:  # requête abandonnée : aucun verdict sur la source
                self.breaker.release(circuit, ticket)
        return releases, report

    async def _limited(self, call: Awaitable, limit: float):
        """Comme ``wait_for``, sans attendre qu'un appel interrompu finisse : la
        source est jugée à son délai, avant l'échéance commune."""
        task = asyncio.ensure_future(call)
        try:
            done, _ = await asyncio.wait([task], timeout=limit)
        except asyncio.CancelledError:
            await self._flights.drop(task, SOURCE_GRACE)
            raise
        if not done:
            await self._flights.drop(task, SOURCE_GRACE)
            raise TimeoutError
        if task.cancelled():  # interrompu par le plugin lui-même
            raise RuntimeError("tache_interrompue")
        return task.result()

    async def _with_fallbacks(
        self,
        search: Callable[[SearchQuery], Awaitable],
        variants: list[SearchQuery],
        exchanges: list,
        renders: RenderTrace,
        report: ProviderReport,
    ) -> list[Release] | SearchOutcome:
        """Le titre préféré, puis ses replis, un à la fois : seulement tant que
        rien ne répond à la question et que la source n'a opposé ni refus ni
        panne. Un 403 ou un 429 ne déclenche jamais un autre essai.
        """
        for position, variant in enumerate(variants):
            report.queries.append(variant.search_title or "")
            start = len(exchanges)
            raw = await search(variant)
            if isinstance(raw, SearchOutcome):
                if raw.status != "complete":
                    return raw
                found = raw.releases
            else:
                found = raw
            if any(reject_reason(release, variant) is None for release in found):
                return raw
            refused = _refused(exchanges[start:])
            if refused or renders.statuses():
                # Des titres restent à essayer : rien n'est conclu. Quand aucun
                # échange n'a abouti, le bilan dit pourquoi à partir de la liste.
                answered = any(e.status < 400 for e in exchanges)
                if position or (refused and answered and position < len(variants) - 1):
                    return SearchOutcome(status="partial", releases=found)
                return raw
        return raw

    def _judge(
        self,
        circuit: str,
        ticket: Ticket,
        report: ProviderReport,
        found: bool,
        answered: bool,
        publish: bool,
    ) -> None:
        kind = report.error_kind
        if report.ok:
            outcome = "ok" if report.found else "empty"
            self.breaker.success(circuit, ticket)
        elif kind == "partial":
            # La source répond : ni panne, ni preuve que tout va bien sans résultat.
            outcome = "partial"
            if found:
                self.breaker.success(circuit, ticket)
            else:
                self.breaker.release(circuit, ticket)
        elif kind == "renderer":
            # Le service de rendu, pas la source : ni panne ni succès pour elle.
            outcome = kind
            self.breaker.release(circuit, ticket)
        elif kind == "timeout" and answered:
            # Elle répondait : c'est notre budget (file d'attente comprise) qui
            # a manqué, pas la source.
            outcome = kind
            self.breaker.release(circuit, ticket)
        else:
            outcome = kind or "provider"
            self.breaker.failure(circuit, outcome, report.retry_after, ticket)
        if circuit == report.provider:  # le flux RSS ne compte pas comme recherche
            metrics = self.metrics.provider(report.provider)
            if publish:
                metrics.call(report.duration_ms, outcome, report.error)
            else:
                metrics.diagnostic(outcome)

    def _check_credentials(self, instance: Instance) -> str:
        secrets = instance.secrets()
        if self._secrets.setdefault(instance.id, secrets) != secrets:
            # Nouveaux identifiants : l'ancienne suspension ne vaut plus.
            self._secrets[instance.id] = secrets
            self.breaker.reset(instance.id, keep_rate_limit=True)
            instance.http.clear_cookies()  # la session de l'ancien compte non plus
        return secrets

    def _cached(self, key: str, *, publish: bool) -> ProviderResult | None:
        if (cached := self.cache.get(key)) is not None:
            ids, saved = cached
            report = ProviderReport(**{k: v for k, v in saved.items() if k in _REPORT_FIELDS})
            report.cached = True
            items = [item for item in map(self.load, ids) if item is not None]
            return ProviderResult(items, report, key)
        if publish:
            return None
        kept = self._previews.get(key)
        if kept is None or kept[0] <= time.monotonic():
            return None
        report = replace(kept[2], cached=True, rejected=dict(kept[2].rejected))
        return ProviderResult(_detached(kept[1]), report, key)

    def forget_previews(self) -> None:
        self._previews.clear()

    async def provider_results(
        self,
        instance: Instance,
        query: SearchQuery,
        *,
        refresh: bool = False,
        publish: bool = True,
        resume: InteractionResume | None = None,
    ) -> ProviderResult:
        """Les releases de cette source conformes à la question, depuis son
        cache ou par un appel. Une même question posée plusieurs fois en même
        temps ne donne qu'un appel.

        ``publish=False`` (diagnostic) : rien n'entre dans l'index ni dans le
        cache persistant ; les sorties Newznab et Stremio n'en voient rien.
        """
        secrets = self._check_credentials(instance)
        variants = localized_queries(instance, query)
        query = variants[0]
        key = provider_key(instance, query, secrets)
        # Une recherche opérationnelle ne doit jamais reprendre le résultat, non
        # indexé, d'un diagnostic en cours : les deux ne s'attendent pas.
        lane = key if publish else f"diagnostic:{key}"
        if resume is not None:
            if publish:
                raise ValueError("reprise dans le diagnostic seulement")
            lane = f"interaction:{resume.id}"
        metrics = self.metrics.provider(instance.id)
        if not refresh and (cached := self._cached(key, publish=publish)) is not None:
            if publish:
                metrics.cache_hits += 1
            else:
                metrics.diagnostic_cache_hits += 1
            return cached
        result, joined = await self._flights.run(
            lane,
            lambda: self._fetch(instance, query, variants, key, publish=publish, resume=resume),
        )
        if joined and not refresh and (cached := self._cached(key, publish=publish)) is not None:
            if publish:
                metrics.cache_hits += 1
            else:
                metrics.diagnostic_cache_hits += 1
            return cached
        # Personne ne reçoit l'objet partagé : le premier servi le marquerait
        # avant que les autres l'aient copié.
        report = replace(result.report, rejected=dict(result.report.rejected))
        return ProviderResult(_detached(result.items), report, key)

    async def _fetch(
        self,
        instance: Instance,
        query: SearchQuery,
        variants: list[SearchQuery],
        key: str,
        *,
        publish: bool,
        resume: InteractionResume | None,
    ) -> ProviderResult:
        """Un appel à la source, partagé par les demandes simultanées."""
        metrics = self.metrics.provider(instance.id)
        if publish:
            metrics.cache_misses += 1
        if resume is not None and self.breaker.state(instance.id)["last_failure_kind"] in {
            "verification_required",
            "session_expired",
            "auth",
        }:
            # L'action explicite permet une seule sonde après validation ;
            # un Retry-After ou une panne réseau ne sont jamais neutralisés.
            self.breaker.reset(instance.id, keep_rate_limit=True)
        ticket = self.breaker.acquire(instance.id)
        if ticket is None:
            if publish:
                metrics.skipped_circuit_open += 1
            circuit = self.breaker.state(instance.id)
            report = ProviderReport(
                instance.id,
                ok=False,
                error="circuit_ouvert",
                error_kind=circuit["last_failure_kind"],
                retry_after=circuit["retry_in_seconds"],
            )
            return ProviderResult([], report, key)
        releases, report = await self._ask(
            instance,
            (lambda i: i.provider.resume_search(query, resume))
            if resume is not None
            else (lambda i: i.provider.search(query)),
            instance.id,
            ticket,
            publish=publish,
            variants=variants if len(variants) > 1 else None,
            # Après une action humaine, les mêmes titres sont recontrôlés.
            search=(lambda q: instance.provider.resume_search(q, resume))
            if resume is not None
            else instance.provider.search,
        )
        if not report.queries and query.search_title:
            report.queries = [query.search_title]
        # Réinitialisé pendant l'appel : cet échec ne vaut plus rien.
        stale = not report.ok and self.breaker.outdated(instance.id, ticket)
        try:
            items = self._index(releases, query, report, publish=publish)
            ids = list(dict.fromkeys(item.id for item in items))
            state, ttl = self._lifetime(report, bool(ids))
            if not stale and resume is None:
                self._keep(key, instance.id, query, state, items, report, ttl, publish)
        except Exception as exc:  # cette source seule échoue, pas la recherche
            log.warning("résultats de %s inutilisables (%s)", instance.id, type(exc).__name__)
            items, report.ok, report.error = [], False, type(exc).__name__
            report.error_kind = "provider"
        return ProviderResult(items, report, key)

    def _keep(
        self,
        key: str,
        provider: str,
        query: SearchQuery,
        state: str,
        items: list[Stored],
        report: ProviderReport,
        ttl: float,
        publish: bool,
    ) -> None:
        if publish:
            ids = list(dict.fromkeys(item.id for item in items))
            self.cache.put(key, provider, query, state, ids, asdict(report), ttl)
            return
        self._previews.pop(key, None)
        if ttl > 0:
            saved = replace(report, rejected=dict(report.rejected))
            self._previews[key] = (time.monotonic() + ttl, _detached(items), saved)
            while len(self._previews) > MAX_PREVIEWS:
                del self._previews[next(iter(self._previews))]

    def _index(
        self,
        releases: list[Release],
        query: SearchQuery,
        report: ProviderReport,
        *,
        publish: bool = True,
    ) -> list[Stored]:
        """Les releases qui répondent à la question, quel que soit le profil qui
        l'a posée ; enregistrées si elles sont publiées.
        """
        canonical = query.media.title if query.media else None
        rejected: Counter[str] = Counter(report.rejected)
        items: list[Stored] = []
        for release in releases:
            if reason := reject_reason(release, query):
                rejected[reason] += 1
                continue
            release = release.model_copy(
                update={
                    "imdb_from_source": bool(release.imdb_id),
                    "tmdb_from_source": bool(release.tmdb_id),
                }
            )
            # La requête par identifiant confirme l'œuvre.
            if query.media and query.media.imdb_id and not release.imdb_id:
                release = release.model_copy(update={"imdb_id": query.media.imdb_id})
            if stored := self._store_one(release, canonical, publish=publish):
                items.append(stored)
            else:
                rejected["illisible"] += 1
        report.rejected = dict(rejected)
        return items

    def _store_one(
        self, release: Release, media_title: str | None = None, *, publish: bool = True
    ) -> Stored | None:
        """Une release aberrante (entier hors bornes…) est écartée seule."""
        try:
            return (self.store if publish else self.preview)(release, media_title)
        except Exception as exc:
            log.warning("release de %s écartée (%s)", release.provider, type(exc).__name__)
            return None

    def _lifetime(self, report: ProviderReport, found: bool) -> tuple[str, int]:
        """(état en cache, durée). Un échec n'est jamais gardé comme un vide."""
        if report.ok:
            return ("positive", self.ttl_positive) if found else ("empty", self.ttl_negative)
        if report.error == "resultat_partiel":
            return "partial", self.ttl_partial
        return "error", self.ttl_error

    def apply_profile(
        self, profile: Profile, result: ProviderResult, *, record: bool = True
    ) -> list[Stored]:
        """Filtres du profil sur les résultats bruts ; complète le bilan."""
        report = result.report
        rejected: Counter[str] = Counter(report.rejected)
        kept: list[Stored] = []
        for item in result.items:
            effective = profile.for_type(item.release.type)
            if item.superseded:
                rejected["substitue"] += 1
            elif effective.providers and item.release.provider not in effective.providers:
                rejected["profil_fournisseur"] += 1
            elif reason := effective.reject_reason(item.release):
                rejected[f"profil_{reason}"] += 1
            else:
                kept.append(item)
        report.rejected, report.kept = dict(rejected), len(kept)
        if not record:
            return kept
        self.metrics.provider(report.provider).results(report.found, report.kept, report.rejected)
        self.last_reports[report.provider] = report
        return kept

    def instances_for(
        self, profile: Profile, media_type: str | None, output: str | None = None
    ) -> list[Instance]:
        """Les sources à interroger ; sans type connu, celles de toutes les variantes.
        ``output`` écarte celles qui se déclarent pour l'autre sortie seulement."""
        if media_type or not profile.variants:
            found = self.registry.enabled(profile.for_type(media_type).providers)
        else:
            choices = [profile, *profile.variants.values()]
            if any(not c.providers for c in choices):
                found = self.registry.enabled()
            else:
                found = self.registry.enabled(tuple({p for c in choices for p in c.providers}))
        return [i for i in found if output is None or output in i.manifest.outputs]

    def admits(self, profile: Profile, item: Stored, *, output: str | None = None) -> bool:
        """Release toujours valable, au regard du profil et de ses fournisseurs."""
        profile = profile.for_type(item.release.type)
        allowed = {
            i.id
            for i in self.registry.enabled(profile.providers)
            if output is None or output in i.manifest.outputs
        }
        return (
            not item.superseded
            and item.release.provider in allowed
            and profile.accepts(item.release)
        )

    def fingerprint(self, profile: Profile) -> str:
        """Ce dont dépend un résultat mis en cache, hors la requête."""
        with profile_allows(profile):
            sources = sorted(
                f"{i.fingerprint}:{i.search_language}"
                f"{i.inspection_key(MediaType.MOVIE)}{i.inspection_key(MediaType.SERIES)}"
                for i in self.instances_for(profile, None)
            )
        # Un réglage ajouté depuis, laissé par défaut, ne change pas l'empreinte.
        later = {"debrid_inspection"}
        rules = [
            p.model_dump(mode="json", exclude=later if p.debrid_inspection else None)
            for p in (profile, *dict(sorted(profile.variants.items())).values())
        ]
        raw = json.dumps([CACHE_FORMAT, rules, sources])
        return hashlib.sha256(raw.encode()).hexdigest()

    async def search(
        self,
        profile: Profile,
        query: SearchQuery,
        *,
        refresh: bool = False,
        output: str | None = None,
    ) -> SearchResult:
        self.metrics.requests += 1
        instances = self.instances_for(profile, query.media_type, output)
        with profile_allows(profile, query.media_type):
            results = await self._collect(instances, query, refresh=refresh)
        kept: list[Stored] = []
        reports = []
        for result in results:
            kept += self.apply_profile(profile, result)
            reports.append(result.report)
        return SearchResult(
            self._finalize(kept, profile.for_type(query.media_type)),
            reports,
            cached=bool(reports) and all(r.cached for r in reports),
            partial=any(not r.ok for r in reports),
        )

    async def _collect(
        self, instances: list[Instance], query: SearchQuery, *, refresh: bool
    ) -> list[ProviderResult]:
        """Toutes les sources à la fois, sous une échéance commune. Celles qui ont
        fini gardent leurs résultats ; une erreur ou un retard ne touche que la
        sienne. Une requête abandonnée interrompt tout, sans tâche orpheline.
        """
        if not instances:
            return []
        tasks = [
            asyncio.create_task(self.provider_results(i, query, refresh=refresh)) for i in instances
        ]
        started = time.monotonic()
        try:
            await asyncio.wait(tasks, timeout=self.budget + DEADLINE_GRACE)
        finally:
            late = [task for task in tasks if not task.done()]
            for task in late:
                task.cancel()
            if late:
                await asyncio.wait(late, timeout=CANCEL_GRACE)
        results = []
        for instance, task in zip(instances, tasks, strict=True):
            report = ProviderReport(instance.id, ok=False, language=instance.search_language)
            report.duration_ms = int((time.monotonic() - started) * 1000)
            if task in late or task.cancelled():
                report.error, report.error_kind = "delai_global_depasse", "timeout"
                log.warning("fournisseur %s : échéance globale atteinte", instance.id)
            elif (error := task.exception()) is not None:
                report.error, report.error_kind = type(error).__name__, "provider"
                log.warning("fournisseur %s : %s", instance.id, type(error).__name__)
            else:
                results.append(task.result())
                continue
            results.append(ProviderResult([], report))
        return results

    @staticmethod
    def _finalize(items: list[Stored], profile: Profile) -> list[Group]:
        unique = list({item.id: item for item in items}.values())
        if priority := profile.provider_priority:
            # La source préférée fournit la version principale d'un groupe.
            unique.sort(
                key=lambda s: (
                    priority.index(s.release.provider)
                    if s.release.provider in priority
                    else len(priority)
                )
            )
        groups = group_releases(unique)
        groups.sort(key=lambda g: quality_order(g, profile))
        return groups

    # -- flux RSS --------------------------------------------------------

    async def refresh_recent(self, limit: int = 100) -> None:
        """Rafraîchissement incrémental borné ; pas d'aspiration."""
        row = self.db.fetchone(
            "SELECT value FROM kv WHERE key = 'rss' AND expires_at > ?", (time.time(),)
        )
        if row:
            return
        self._mark_feed(self.rss_refresh)
        # Ce flux n'alimente que Newznab : une source Stream seule n'est pas sondée.
        instances = [
            i
            for i in self.registry.enabled()
            if "recent" in i.manifest.capabilities and "download" in i.manifest.outputs
        ]

        async def feed_of(instance: Instance) -> bool:
            self._check_credentials(instance)
            circuit = feed(instance.id)
            ticket = self.breaker.acquire(circuit)
            if ticket is None:
                return False
            releases, report = await self._ask(
                instance, lambda i: i.provider.recent(limit), circuit, ticket
            )
            for release in releases[:limit]:
                self._store_one(release)
            return report.ok

        done = await asyncio.gather(*(feed_of(i) for i in instances), return_exceptions=True)
        if any(ok is not True for ok in done):
            # Une source sautée ou en échec ne doit pas attendre tout l'intervalle.
            self._mark_feed(min(60, self.rss_refresh))

    def _mark_feed(self, seconds: float) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO kv (key, value, expires_at) VALUES ('rss', '1', ?)",
            (time.time() + seconds,),
        )

    async def recent(
        self, profile: Profile, limit: int = 500, *, output: str | None = None
    ) -> list[Group]:
        await self.refresh_recent()
        rows = self.db.fetchall(
            "SELECT id, payload, media_title, first_seen, imdb_id, tmdb_id, size_ref, superseded "
            "FROM releases WHERE superseded = 0 ORDER BY first_seen DESC LIMIT ?",
            (limit,),
        )
        items = [i for i in map(self._stored, rows) if self.admits(profile, i, output=output)]
        groups = group_releases(items)
        groups.sort(key=lambda g: (-g.primary.published, g.primary.id))
        return groups
