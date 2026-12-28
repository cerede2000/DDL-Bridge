"""Pipeline de résolution : liens d'un fournisseur → états vérifiés."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import Counter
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
from ddl_bridge.providers.registry import Instance, ProviderRegistry
from ddl_bridge.resolve.pages import analyze_page, is_hoster
from ddl_bridge.resolve.renderer import BrowserRenderer
from ddl_bridge.sdk import Candidate, Release, Resolution, contradiction
from ddl_bridge.sdk import ResolutionState as State
from ddl_bridge.search.engine import Stored

log = logging.getLogger("ddl_bridge.resolve")
PROBE_BYTES = 1024
PAGE_BYTES = 128 * 1024
MAX_HOPS = 5
MAX_PACKAGES = 6
EXPIRY_MARGIN = 60
FAILURES_BEFORE_PAUSE = 3  # échecs de suite d'une source avant de la laisser
PAUSE_SECONDS = 30
_PART_RE = re.compile(r"\.part0*(\d+)\.rar(?:\.html?)?$", re.IGNORECASE)


def _file_name(candidate: Candidate) -> str:
    return candidate.filename or urlsplit(candidate.url).path.rsplit("/", 1)[-1]


def _other_edition(release: Release, *names: str) -> Resolution | None:
    for name in names:
        if field_name := contradiction(release, unquote(name)):
            return Resolution(state=State.ERROR, detail=f"edition_divergente_{field_name}")
    return None


def part_number(candidate: Candidate) -> int | None:
    """Champ explicite, sinon ``.partN.rar`` dans le nom de fichier ou l'URL."""
    if candidate.part is not None:
        return candidate.part
    for name in (candidate.filename or "", urlsplit(candidate.url).path):
        if match := _PART_RE.search(name):
            return int(match.group(1))
    return None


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
    ) -> None:
        self.db = db
        self.registry = registry
        self.limiter = limiter
        self.hosters = hosters
        self.renderer = renderer
        self.ttl = ttl
        self._probes: dict[str, SafeHttp] = {}
        self._links: dict[str, tuple[float, list[Candidate]]] = {}
        self._failures: dict[str, tuple[int, float]] = {}  # source → (échecs, reprise)
        self.stats: dict[str, Counter] = {}

    async def close(self) -> None:
        for client in self._probes.values():
            await client.close()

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
        self, item: Stored, *, fresh: bool = False, work: set[str] | None = None
    ) -> list[Candidate]:
        instance = self.registry.get(item.release.provider)
        if instance is None:
            return []
        cached = self._links.get(item.id)
        if cached and not fresh and cached[0] > time.monotonic():
            return cached[1]
        failures, resume_at = self._failures.get(instance.id, (0, 0.0))
        if not fresh and resume_at > time.monotonic():
            return []  # source en panne : ne rien dépenser pour elle
        if work is not None:
            work.add(item.id)
        try:
            links = await asyncio.wait_for(
                instance.provider.get_links(item.release), instance.timeout
            )
        except Exception as exc:
            log.warning("liens de %s indisponibles (%s)", instance.id, type(exc).__name__)
            pause = PAUSE_SECONDS if failures + 1 >= FAILURES_BEFORE_PAUSE else 0
            self._failures[instance.id] = (failures + 1, time.monotonic() + pause)
            return []
        self._failures.pop(instance.id, None)
        if len(self._links) > 2000:
            self._links.clear()
        self._links[item.id] = (time.monotonic() + min(self.ttl, 300), links)
        return links

    @staticmethod
    def _key(candidate: Candidate) -> str:
        return hashlib.sha256(candidate.url.encode()).hexdigest()[:32]

    async def resolve(
        self,
        item: Stored,
        candidate: Candidate,
        *,
        fresh: bool = False,
        work: set[str] | None = None,
    ) -> Resolution:
        if refused := _other_edition(item.release, _file_name(candidate)):
            return refused
        key = self._key(candidate)
        if not fresh:
            row = self.db.fetchone(
                "SELECT payload FROM resolutions WHERE release_id = ? AND link_key = ? "
                "AND expires_at > ?",
                (item.id, key, time.time()),
            )
            if row:
                return Resolution.model_validate_json(row["payload"])
        if work is not None:
            work.add(key)
        instance = self.registry.get(item.release.provider)
        if instance is None:
            return Resolution(state=State.UNAVAILABLE, detail="fournisseur_desactive")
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
            result = _other_edition(item.release, path) or result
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
        if candidate.expires_at and candidate.expires_at - EXPIRY_MARGIN <= time.time():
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
            links = await self.candidates(member, fresh=fresh, work=result.work)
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
                        renewed = await self.candidates(member, fresh=True, work=result.work)
                        for other in dict(split_packages(renewed)).get(name, []):
                            if (other.part, other.filename) == (candidate.part, candidate.filename):
                                candidate = other
                                resolution = await self.resolve(
                                    member, other, fresh=True, work=result.work
                                )
                                break
                    if resolution.state not in states:
                        result.excluded[resolution.state.value] += 1
                        complete = False
                        break
                    resolutions.append(resolution)
                if complete and resolutions:
                    result.packages.append(Package(member, name, candidates, resolutions))
        return result
