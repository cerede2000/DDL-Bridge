"""Pipeline de résolution : liens d'un fournisseur → états vérifiés."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import re
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from ddl_bridge.db.database import Database
from ddl_bridge.net.http import (
    DomainLimiter,
    Fetched,
    FetchError,
    RateLimited,
    SafeHttp,
    TooManyRedirects,
)
from ddl_bridge.net.safety import BlockedDestination, HostPolicy, origin
from ddl_bridge.parsing.release import parse_release
from ddl_bridge.providers.registry import Instance, ProviderRegistry
from ddl_bridge.resolve.pages import analyze_page, is_hoster
from ddl_bridge.resolve.renderer import BrowserRenderer
from ddl_bridge.sdk import Candidate, Release, Resolution, contradiction, substituted
from ddl_bridge.sdk import ResolutionState as State
from ddl_bridge.search.engine import Stored, supersede

log = logging.getLogger("ddl_bridge.resolve")
PROBE_BYTES = 1024
PAGE_BYTES = 128 * 1024
MAX_HOPS = 5
MAX_PACKAGES = 6
EXPIRY_MARGIN = 60
FAILURES_BEFORE_PAUSE = 3  # échecs de suite d'une source avant de la laisser
PAUSE_SECONDS = 30
MAX_SHARES = 3  # quand d'autres attendent, une source a au plus 1/3 du délai
CACHE_RESERVE = 0.1  # part du délai toujours gardée aux sources qui attendent
MARGIN = 0.25  # secondes avant la fin, pour rendre ce qui est déjà acquis
RESOLUTION_FORMAT = 3  # à incrémenter quand les contrôles d'une résolution changent
SUBSTITUTED = "fichier_substitue"
# Entre une taille annoncée (« 4,2 Go », en Gio ou en Go) et des octets de liens.
DECLARED_TOLERANCE = 0.12
_PART_RE = re.compile(r"\.part0*(\d+)\.rar(?:\.html?)?$", re.IGNORECASE)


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


def _one_episode(release: Release) -> bool:
    """La taille annoncée est celle d'un seul fichier, pas d'un ensemble."""
    return release.type == "movie" or len(release.episodes) == 1


def _expired(expires_at: float | None) -> bool:
    return expires_at is not None and expires_at - EXPIRY_MARGIN <= time.time()


def _magic_is_video(body: bytes) -> bool:
    return (
        body[4:8] == b"ftyp"
        or body.startswith(b"\x1a\x45\xdf\xa3")  # Matroska / WebM
        or (body.startswith(b"RIFF") and body[8:11] == b"AVI")
        or (len(body) > 188 and body[0] == 0x47 and body[188] == 0x47)  # MPEG-TS
    )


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

    @property
    def fresh(self) -> bool:
        return bool(self.work)

    @property
    def usable(self) -> bool:
        return bool(self.packages)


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


# Le délai de la demande en cours (voir ``Resolver.turn``) et, pour une source
# en panne, l'interdiction de l'appeler : seuls les verdicts connus servent.
_TURN: ContextVar[Turn | None] = ContextVar("turn", default=None)
_OFFLINE: ContextVar[bool] = ContextVar("offline", default=False)


@dataclass
class Turn:
    """Le délai de vérification d'une demande, partagé entre les sources.

    Une source attendue par d'autres n'a qu'une part du délai pour les versions
    qui ne donnent rien. Qui dépasse cette part est laissée : les autres sources
    gardent le temps qui reste.
    """

    budget: float
    deadline: float
    pending: dict[str, set[str]]  # versions restant à vérifier, par source
    # secondes passées, par source, sans donner de version utilisable
    wasted: defaultdict[str, float] = field(default_factory=lambda: defaultdict(float))
    produced: set[str] = field(default_factory=set)  # ont donné une version utilisable
    stalled: set[str] = field(default_factory=set)  # hors délai dans cette demande
    skipped: set[str] = field(default_factory=set)  # non appelées dans cette demande
    current: str | None = None
    since: float = 0.0
    share: float = 0.0


class ReadOnly:
    """La base, sans les écritures."""

    def __init__(self, db: Database) -> None:
        self.fetchone = db.fetchone
        self.fetchall = db.fetchall

    def execute(self, sql: str, params: tuple = ()) -> int:
        return 0


class Resolver:
    def __init__(
        self,
        db: Database,
        registry: ProviderRegistry,
        limiter: DomainLimiter,
        hosters: tuple[str, ...],
        renderer: BrowserRenderer | None = None,
        *,
        ttl: int = 900,
        settings_key: str = "",
        titles: Callable[[Stored], Awaitable[tuple[str, ...]]] | None = None,
    ) -> None:
        self.db = db
        self.registry = registry
        self.limiter = limiter
        self.hosters = hosters
        self.renderer = renderer
        self.ttl = ttl
        self.settings_key = settings_key  # réglages globaux qui changent un verdict
        self.titles = titles  # titres connus d'une œuvre, demandés au besoin
        self._probes: dict[str, SafeHttp] = {}
        self._links: dict[str, tuple[float, list[Candidate]]] = {}
        self._failures: dict[str, tuple[int, float]] = {}  # source → (échecs, reprise)
        self._stalls: dict[str, tuple[int, float]] = {}  # idem, pour les délais dépassés
        self.stats: dict[str, Counter] = {}

    def observer(self) -> Resolver:
        """Les mêmes vérifications sans trace : ni verdict mémorisé, ni taille de
        référence, ni retrait d'édition, ni pause de source. Pour le diagnostic.
        """
        view = copy.copy(self)
        view.db = ReadOnly(self.db)  # type: ignore[assignment]
        view._links = {}
        view._failures = dict(self._failures)
        view._stalls = dict(self._stalls)
        view.stats = {}
        return view

    async def close(self) -> None:
        for client in self._probes.values():
            await client.close()

    async def reset_provider_state(self, changed: set[str]) -> None:
        """Vider les candidats et les clients liés à l'ancienne politique réseau."""
        self._links.clear()
        for name in changed:
            self.forget_failures(name)
            self.stats.pop(name, None)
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
    ) -> list[Candidate]:
        instance = self.registry.get(item.release.provider)
        if instance is None or item.superseded:
            return []
        cached = self._links.get(item.id)
        if cached and not fresh and cached[0] > time.monotonic():
            return list(cached[1])
        _, resume_at = self._failures.get(instance.id, (0, 0.0))
        # La pause protège les recherches ; une remise (hors délai partagé) essaie.
        paused = not fresh and _TURN.get() is not None and resume_at > time.monotonic()
        if _OFFLINE.get() or paused:
            return []  # source en panne : ne rien dépenser pour elle
        if work is not None:
            work.add(item.id)
        try:
            current = await asyncio.wait_for(
                instance.provider.details(item.release), instance.timeout
            )
            links = await asyncio.wait_for(
                instance.provider.get_links(item.release), instance.timeout
            )
        except Exception as exc:
            log.warning("liens de %s indisponibles (%s)", instance.id, type(exc).__name__)
            self._failed(instance.id)
            if failed is not None:
                failed.add(item.id)  # un échec n'est pas une liste vide
            return []
        self._failures.pop(instance.id, None)
        links = self._unchanged(item, current, links)
        if len(self._links) > 2000:
            self._links.clear()
        if not item.superseded:  # une liste vide aussi remplace l'ancienne
            self._links[item.id] = (time.monotonic() + min(self.ttl, 300), list(links))
        return links

    def _failed(self, name: str, table: dict[str, tuple[int, float]] | None = None) -> None:
        table = self._failures if table is None else table
        failures, _ = table.get(name, (0, 0.0))
        pause = PAUSE_SECONDS if failures + 1 >= FAILURES_BEFORE_PAUSE else 0
        table[name] = (failures + 1, time.monotonic() + pause)

    def paused(self, name: str) -> bool:
        now = time.monotonic()
        return any(t.get(name, (0, 0.0))[1] > now for t in (self._failures, self._stalls))

    def forget_failures(self, name: str) -> None:
        self._failures.pop(name, None)
        self._stalls.pop(name, None)

    def stalled(self, name: str) -> None:
        """Une source qui dépasse sa part de délai est en panne : après plusieurs
        fois, elle n'est plus appelée le temps d'une pause."""
        log.warning("%s trop lent pour le délai de vérification", name)
        self._failed(name, self._stalls)

    @contextmanager
    def turn(self, budget: float, members: Iterable[Stored]) -> Iterator[Turn]:
        """Une demande bornée par ``budget`` secondes, sur ces versions."""
        pending: dict[str, set[str]] = {}
        for member in members:
            pending.setdefault(member.release.provider, set()).add(member.id)
        turn = Turn(budget, time.monotonic() + budget, pending)
        token = _TURN.set(turn)
        try:
            yield turn
        finally:
            _TURN.reset(token)

    def expired(self, turn: Turn) -> None:
        """Le délai de la demande est tombé pendant une vérification : la source
        n'est en cause que si elle avait eu sa part entière."""
        if turn.current and time.monotonic() - turn.since >= 0.9 * turn.share:
            turn.stalled.add(turn.current)
            self.stalled(turn.current)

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
            if _one_episode(item.release) and all(sizes) and is_complete(package):
                total = sum(sizes)  # type: ignore[arg-type]
                changed |= substituted(item.size_ref, total, DECLARED_TOLERANCE)
            if changed:
                dropped = True
            else:
                kept += package
        # Un pack dont un fichier change n'est plus le même pack.
        if dropped and (not kept or not _one_episode(item.release)):
            self._retire(item)
            return []
        return kept

    @staticmethod
    def _key(candidate: Candidate) -> str:
        return hashlib.sha256(candidate.url.encode()).hexdigest()[:32]

    def _cache_key(self, instance: Instance, candidate: Candidate) -> str:
        """Tout ce dont dépend un verdict : lien, en-têtes, fournisseur et sa
        politique réseau, réglages de résolution. Rien n'en est lisible en base.
        """
        raw = json.dumps(
            [
                RESOLUTION_FORMAT,
                instance.fingerprint,
                self.settings_key,
                candidate.url,
                sorted(candidate.headers.items()),
                candidate.filename,
                candidate.size,
                candidate.needs_render,
                candidate.expires_at,
            ]
        )
        return hashlib.sha256(raw.encode()).hexdigest()

    async def _other_edition(self, item: Stored, name: str) -> Resolution | None:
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
        if refused := await self._other_edition(item, _file_name(candidate)):
            return refused
        instance = self.registry.get(item.release.provider)
        if instance is None:
            return Resolution(state=State.UNAVAILABLE, detail="fournisseur_desactive")
        key = self._cache_key(instance, candidate)
        offline = _OFFLINE.get()
        if not fresh or offline:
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
        try:
            result = await asyncio.wait_for(
                self._resolve(instance, item.release, candidate), instance.timeout * 2
            )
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
        if result.url:  # la destination peut révéler un autre fichier
            path = urlsplit(result.url).path.rsplit("/", 1)[-1]
            result = await self._other_edition(item, path) or result
        if result.url and candidate.expires_at:  # le lien borne tout verdict sur lui
            expiry = min(candidate.expires_at, result.expires_at or candidate.expires_at)
            result = result.model_copy(update={"expires_at": expiry})
        if result.state == State.PLAYABLE_HTTP and self._changed_size(
            item, _probe_slot(candidate), result.size
        ):
            self._retire(item)
            return Resolution(state=State.ERROR, detail=SUBSTITUTED)
        self.stats.setdefault(instance.id, Counter())[result.state.value] += 1
        ttl = self.ttl
        if result.state not in (State.PLAYABLE_HTTP, State.PLAYABLE_HLS, State.HOSTER_LINK):
            ttl = 60 if result.state in (State.ERROR, State.RATE_LIMITED) else 600
        expires = time.time() + ttl
        if result.expires_at:
            expires = min(expires, result.expires_at - EXPIRY_MARGIN)
        self.db.execute(
            "INSERT OR REPLACE INTO resolutions (release_id, link_key, payload, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (item.id, key, result.model_dump_json(), expires),
        )
        return result

    async def _resolve(
        self, instance: Instance, release: Release, candidate: Candidate
    ) -> Resolution:
        if _expired(candidate.expires_at):
            return Resolution(state=State.EXPIRED, detail="url_temporaire_expiree")
        unwrapped = await instance.provider.resolve(release, candidate)
        if isinstance(unwrapped, Resolution):
            return unwrapped
        return await self._follow(instance, unwrapped)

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
                    headers = {}  # jamais d'en-têtes secrets vers une autre origine
                url = response.url
                if is_hoster(url, self.hosters):
                    continue
            html = None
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
                return self._classify_media(response, url, candidate, bool(headers))
            if verdict.follow:
                if origin(verdict.follow) != origin(url):
                    headers = {}
                url = verdict.follow
                continue
            if (
                not rendered
                and (verdict.needs_javascript or candidate.needs_render)
                and instance.allow_render
                and self.renderer is not None
                and self.renderer.allows(url)
            ):
                rendered = True
                result = await self.renderer.render(url, instance.policy.private_hosts)
                if result is not None:
                    after = analyze_page(result.html, result.url, self.hosters)
                    if after.follow:
                        url, headers = after.follow, {}
                        continue
                    return Resolution(state=after.state or State.EXTERNAL, detail=after.detail)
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
        response: Fetched, url: str, candidate: Candidate, needs_headers: bool
    ) -> Resolution:
        body, kind = response.body, response.content_type
        media = Resolution(
            state=State.PLAYABLE_HTTP,
            url=url,
            content_type=kind or None,
            expires_at=candidate.expires_at,
            needs_headers=needs_headers,
        )
        if "mpegurl" in kind or body.startswith(b"#EXTM3U"):
            if body.startswith(b"#EXTM3U"):
                return media.model_copy(update={"state": State.PLAYABLE_HLS})
            return Resolution(state=State.ERROR, detail="playlist_invalide")
        if body and (_magic_is_video(body) or kind.startswith("video/")):
            return media.model_copy(update={"size": _total_size(response) or candidate.size})
        return Resolution(state=State.UNAVAILABLE, detail="contenu_non_video")

    # -- versions ---------------------------------------------------------

    async def qualify(
        self, members: list[Stored], states: frozenset[State], *, fresh: bool = False
    ) -> Qualification:
        """Conditionnements complets dont tous les liens sont dans ``states``.

        Les miroirs d'une même édition sont essayés l'un après l'autre ; une
        partie manquante écarte le conditionnement entier.
        """
        result = Qualification()
        for member in members:
            try:
                await self._within_turn(member, states, fresh, result)
            except Exception as exc:  # une source défaillante n'emporte pas les autres
                log.warning("release %s écartée (%s)", member.id[:8], type(exc).__name__)
                result.excluded["erreur"] += 1
        # Retirée pendant la vérification : plus rien d'elle n'est utilisable.
        result.packages = [
            p
            for p in result.packages
            if not p.member.superseded and not self._superseded(p.member.id)
        ]
        return result

    def _superseded(self, ident: str) -> bool:
        """Retirée par une autre demande, qui travaille sur sa propre copie."""
        row = self.db.fetchone("SELECT superseded FROM releases WHERE id = ?", (ident,))
        return bool(row and row["superseded"])

    def _known(self, ident: str) -> bool:
        cached = self._links.get(ident)
        return bool(cached and cached[0] > time.monotonic())

    def _share(self, turn: Turn, waiting: dict[str, set[str]]) -> float:
        """La part d'une source selon ce que les autres ont encore à faire."""
        working = sum(
            1
            for name, ids in waiting.items()
            if name not in turn.stalled
            and not self.paused(name)
            and not all(self._known(i) for i in ids)
        )
        if working:
            return turn.budget / min(working + 1, MAX_SHARES)
        # Ce qui est déjà connu se vérifie vite, encore faut-il y arriver.
        return turn.budget * (1 - CACHE_RESERVE) if waiting else turn.budget

    async def _within_turn(
        self, member: Stored, states: frozenset[State], fresh: bool, result: Qualification
    ) -> None:
        turn = _TURN.get()
        if turn is None:  # remise ou diagnostic isolé : les délais de la source
            await self._qualify_member(member, states, fresh, result)
            return
        source = member.release.provider
        turn.pending.get(source, set()).discard(member.id)
        waiting = {name: ids for name, ids in turn.pending.items() if ids and name != source}
        share = self._share(turn, waiting)
        spent = turn.wasted[source]
        before = len(result.packages)
        if source in turn.stalled or self.paused(source) or (waiting and spent >= share):
            turn.skipped.add(source)
            token = _OFFLINE.set(True)
            try:
                await self._qualify_member(member, states, fresh, result)
            finally:
                _OFFLINE.reset(token)
            if len(result.packages) == before:
                result.excluded["source_lente"] += 1
            return
        turn.current, turn.since, turn.share = source, time.monotonic(), share
        done = len(result.work)
        remaining = turn.deadline - turn.since
        limit = None
        if waiting:  # la part, sans jamais prendre ce qu'il faut pour atteindre les autres
            reserve = CACHE_RESERVE * turn.budget
            limit = min(share - spent, max(remaining - reserve, 0.0))
        if before:  # un miroir est déjà utilisable : ne pas le perdre avec la demande
            last = max(remaining - min(MARGIN, 0.05 * turn.budget), 0.0)
            limit = last if limit is None else min(limit, last)
        if limit is None or limit >= remaining:  # le délai de la demande suffit
            await self._qualify_member(member, states, fresh, result)
        else:
            bound = asyncio.timeout(limit)
            try:
                async with bound:
                    await self._qualify_member(member, states, fresh, result)
            except TimeoutError:
                if not bound.expired():
                    raise
                elapsed = time.monotonic() - turn.since
                turn.wasted[source] += elapsed
                turn.stalled.add(source)
                # En cause seulement si elle a vraiment eu du temps : d'un coup, ou
                # en tout sans jamais rien donner. Pas pour un reste de délai.
                due = 0.9 * min(share, turn.budget / 2)
                if elapsed >= due or (source not in turn.produced and turn.wasted[source] >= due):
                    self.stalled(source)
                result.excluded["source_lente"] += 1
                turn.current = None
                return
        elapsed = time.monotonic() - turn.since
        if len(result.packages) > before:
            turn.produced.add(source)
            if len(result.work) > done and elapsed < share:
                self._stalls.pop(source, None)  # elle répond de nouveau
        else:
            turn.wasted[source] += elapsed
        turn.current = None

    async def _qualify_member(
        self, member: Stored, states: frozenset[State], fresh: bool, result: Qualification
    ) -> None:
        failed: set[str] = set()
        links = await self.candidates(member, fresh=fresh, work=result.work, failed=failed)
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
                if resolution.state == State.EXPIRED and attempt and not refreshed:
                    refreshed = True  # une seule nouvelle tentative auprès de la source
                    renewed = await self.candidates(
                        member, fresh=True, work=result.work, failed=failed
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
                if resolution.state not in states:
                    result.excluded[resolution.state.value] += 1
                    complete = False
                    break
                resolutions.append(resolution)
            if complete and resolutions:
                result.packages.append(Package(member, name, candidates, resolutions))
        if failed:
            result.excluded["source_en_echec"] += 1
