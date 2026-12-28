"""Moteur unique : interrogation fédérée, index local, cache et déduplication."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import weakref
from collections import Counter
from dataclasses import asdict, dataclass, field, replace

from ddl_bridge.db.database import Database
from ddl_bridge.parsing.release import RESOLUTION_ORDER, SOURCE_ORDER
from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.profiles import Profile
from ddl_bridge.providers.registry import Instance, ProviderRegistry
from ddl_bridge.sdk import Release, SearchOutcome, SearchQuery, release_identity, substituted
from ddl_bridge.search.matching import reject_reason

log = logging.getLogger("ddl_bridge.search")
CACHE_FORMAT = 4  # à incrémenter quand l'identité ou le filtrage changent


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

    @property
    def status(self) -> str:
        if not self.ok:
            return {
                "delai_depasse": "timeout",
                "resultat_partiel": "partial",
                "verification_required": "verification_required",
            }.get(self.error, "error")
        if not self.found:
            return "empty"
        return "ok" if self.kept else "filtered"

    def public(self) -> dict:
        return {**asdict(self), "status": self.status}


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


def supersede(db: Database, release_id: str) -> None:
    """La source a changé de fichier : cette release ne désigne plus rien.

    Les recherches en cache sont oubliées pour que la suivante interroge la source.
    """
    db.execute("UPDATE releases SET superseded = 1 WHERE id = ?", (release_id,))
    db.execute("DELETE FROM observed WHERE release_id = ?", (release_id,))
    db.execute("DELETE FROM search_cache WHERE release_ids LIKE ?", (f'%"{release_id}"%',))
    log.warning("release %s : fichier substitué par la source", release_id[:8])


def quality_order(group: Group) -> tuple:
    r = group.primary.release
    return (
        r.season or 0,
        r.episodes,
        RESOLUTION_ORDER.get(r.resolution, 4),
        SOURCE_ORDER.get(r.source or "", 99),
        -(r.size or 0),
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
        rss_refresh: int = 900,
    ) -> None:
        self.db = db
        self.registry = registry
        self.budget = budget
        self.ttl_positive = ttl_positive
        self.ttl_negative = ttl_negative
        self.ttl_partial = ttl_partial
        self.rss_refresh = rss_refresh
        self.last_reports: dict[str, ProviderReport] = {}
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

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

    def _revision(self, base: str, size: int | None) -> tuple[str, int]:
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

    async def _ask(self, instance: Instance, call) -> tuple[list[Release], ProviderReport]:
        started = time.monotonic()
        report = ProviderReport(instance.id, ok=True)
        releases: list[Release] = []
        try:
            raw = await asyncio.wait_for(call(instance), min(instance.timeout, self.budget))
            if isinstance(raw, SearchOutcome):
                if raw.status == "verification_required":
                    report.ok, report.error = False, "verification_required"
                    raw = []
                else:
                    if raw.status == "partial":
                        report.ok, report.error = False, "resultat_partiel"
                    raw = raw.releases
            releases = [r.model_copy(update={"provider": instance.id}) for r in raw]
            report.found = len(releases)
            releases, ambiguous, duplicates = without_ambiguity(releases)
            if duplicates:
                report.rejected["doublon_exact"] = duplicates
            if ambiguous:
                report.rejected["ambigu"] = ambiguous
                log.warning("fournisseur %s : %d éditions ambiguës", instance.id, ambiguous)
        except TimeoutError:
            report.ok, report.error = False, "delai_depasse"
        except Exception as exc:
            report.ok, report.error = False, type(exc).__name__
            log.warning("fournisseur %s : %s", instance.id, type(exc).__name__)
        report.duration_ms = int((time.monotonic() - started) * 1000)
        if report.error == "delai_depasse":
            log.warning(
                "fournisseur %s : délai de recherche dépassé (%dms)",
                instance.id,
                report.duration_ms,
            )
        return releases, report

    def _cache_get(
        self, profile: str, key: str
    ) -> tuple[list[Stored], list[ProviderReport]] | None:
        row = self.db.fetchone(
            "SELECT release_ids, reports FROM search_cache "
            "WHERE profile = ? AND key = ? AND expires_at > ?",
            (profile, key, time.time()),
        )
        if not row:
            return None
        items = [self.load(i) for i in json.loads(row["release_ids"])]
        reports = [replace(ProviderReport(**r), cached=True) for r in json.loads(row["reports"])]
        return [item for item in items if item is not None], reports

    def _cache_put(
        self, profile: str, key: str, ids: list[str], ttl: int, reports: list[ProviderReport]
    ) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO search_cache (profile, key, release_ids, expires_at, reports) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                profile,
                key,
                json.dumps(ids),
                time.time() + ttl,
                json.dumps([asdict(report) for report in reports]),
            ),
        )

    def admits(self, profile: Profile, item: Stored) -> bool:
        """Release toujours valable, au regard du profil et de ses fournisseurs."""
        allowed = {i.id for i in self.registry.enabled(profile.providers)}
        return (
            not item.superseded
            and item.release.provider in allowed
            and profile.accepts(item.release)
        )

    def fingerprint(self, profile: Profile) -> str:
        """Ce dont dépend un résultat mis en cache, hors la requête."""
        sources = sorted(i.fingerprint for i in self.registry.enabled(profile.providers))
        raw = json.dumps([CACHE_FORMAT, profile.model_dump(mode="json"), sources])
        return hashlib.sha256(raw.encode()).hexdigest()

    async def search(self, profile: Profile, query: SearchQuery) -> SearchResult:
        raw = self.fingerprint(profile) + query.model_dump_json()
        key = hashlib.sha256(raw.encode()).hexdigest()
        lock_key = f"{profile.id}:{key}"
        lock = self._locks.get(lock_key)
        if lock is None:
            self._locks[lock_key] = lock = asyncio.Lock()
        async with lock:
            cached = self._cache_get(profile.id, key)
            if cached is not None:
                items, cached_reports = cached
                for report in cached_reports:
                    self.last_reports[report.provider] = report
                return SearchResult(
                    self._finalize([i for i in items if self.admits(profile, i)]),
                    cached_reports,
                    cached=True,
                    partial=any(not r.ok for r in cached_reports),
                )
            instances = self.registry.enabled(profile.providers)
            results = await asyncio.gather(
                *(self._ask(i, lambda inst: inst.provider.search(query)) for i in instances)
            )
            kept: list[Stored] = []
            reports = []
            canonical = query.media.title if query.media else None
            for releases, report in results:
                rejected: Counter[str] = Counter()
                for release in releases:
                    reason = reject_reason(release, query)
                    if reason is None:
                        if profile_reason := profile.reject_reason(release):
                            reason = f"profil_{profile_reason}"
                    if reason:
                        rejected[reason] += 1
                        continue
                    # La requête par identifiant confirme l'œuvre.
                    if query.media and query.media.imdb_id and not release.imdb_id:
                        release = release.model_copy(update={"imdb_id": query.media.imdb_id})
                    kept.append(self.store(release, canonical))
                    report.kept += 1
                report.rejected.update(rejected)
                reports.append(report)
                self.last_reports[report.provider] = report
            partial = any(not r.ok for r in reports)
            ttl = self.ttl_positive if kept else self.ttl_negative
            if partial:
                ttl = min(ttl, self.ttl_partial)
            self._cache_put(profile.id, key, list(dict.fromkeys(k.id for k in kept)), ttl, reports)
            return SearchResult(self._finalize(kept), reports, partial=partial)

    @staticmethod
    def _finalize(items: list[Stored]) -> list[Group]:
        unique = list({item.id: item for item in items}.values())
        groups = group_releases(unique)
        groups.sort(key=quality_order)
        return groups

    # -- flux RSS --------------------------------------------------------

    async def refresh_recent(self, limit: int = 100) -> None:
        """Rafraîchissement incrémental borné ; pas d'aspiration."""
        row = self.db.fetchone(
            "SELECT value FROM kv WHERE key = 'rss' AND expires_at > ?", (time.time(),)
        )
        if row:
            return
        self.db.execute(
            "INSERT OR REPLACE INTO kv (key, value, expires_at) VALUES ('rss', '1', ?)",
            (time.time() + self.rss_refresh,),
        )
        instances = [i for i in self.registry.enabled() if "recent" in i.manifest.capabilities]
        results = await asyncio.gather(
            *(self._ask(i, lambda inst: inst.provider.recent(limit)) for i in instances)
        )
        for releases, _report in results:
            for release in releases[:limit]:
                self.store(release)

    async def recent(self, profile: Profile, limit: int = 500) -> list[Group]:
        await self.refresh_recent()
        rows = self.db.fetchall(
            "SELECT id, payload, media_title, first_seen, imdb_id, tmdb_id, size_ref, superseded "
            "FROM releases WHERE superseded = 0 ORDER BY first_seen DESC LIMIT ?",
            (limit,),
        )
        items = [i for i in map(self._stored, rows) if self.admits(profile, i)]
        groups = group_releases(items)
        groups.sort(key=lambda g: (-g.primary.published, g.primary.id))
        return groups
