"""Catalogue JSON : voir ``docs/PROVIDERS.md`` pour le format."""

from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, model_validator

from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.providers.builtin.common import release_from_name
from ddl_bridge.sdk import (
    Candidate,
    Provider,
    ProviderError,
    Release,
    SearchQuery,
    edition_key,
    substituted,
)

MAX_CATALOG_BYTES = 10 * 1024 * 1024


class JsonCatalogConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Path | None = None
    url: str | None = None
    refresh_seconds: int = 300

    @model_validator(mode="after")
    def _one_source(self):
        if bool(self.path) == bool(self.url):
            raise ValueError("indiquer « path » ou « url »")
        return self

    def derived_domains(self) -> list[str]:
        return [urlsplit(self.url).hostname or ""] if self.url else []


class JsonCatalogProvider(Provider):
    config_model = JsonCatalogConfig

    def __init__(self, context) -> None:
        super().__init__(context)
        self._releases: list[Release] = []
        self._links: dict[tuple[str, str], list[Candidate]] = {}  # (ref, édition)
        self._loaded_at = float("-inf")

    async def _load(self) -> None:
        if time.monotonic() - self._loaded_at < self.config.refresh_seconds:
            return
        if self.config.path:
            if self.config.path.stat().st_size > MAX_CATALOG_BYTES:
                raise ProviderError("catalogue trop volumineux")
            data = json.loads(self.config.path.read_text(encoding="utf-8"))
        else:
            response = await self.http.get(self.config.url, max_bytes=MAX_CATALOG_BYTES)
            if response.status != 200:
                raise ProviderError(f"catalogue indisponible (HTTP {response.status})")
            data = response.json()
        entries: dict[tuple[str, str], tuple[Release, list[Candidate]]] = {}
        ambiguous: set[tuple[str, str]] = set()
        for entry in data.get("releases", []):
            try:
                release = release_from_name(
                    str(entry["id"]),
                    str(entry["name"]),
                    title=entry.get("title"),
                    type=entry.get("type"),
                    aliases=tuple(entry.get("aliases") or ()),
                    year=entry.get("year"),
                    imdb_id=entry.get("imdb_id"),
                    tmdb_id=entry.get("tmdb_id"),
                    season=entry.get("season"),
                    episodes=tuple(entry.get("episodes") or ()),
                    languages=tuple(entry.get("languages") or ()),
                    resolution=entry.get("resolution"),
                    source=entry.get("source"),
                    video_codec=entry.get("video_codec"),
                    audio_codec=entry.get("audio_codec"),
                    hdr=entry.get("hdr"),
                    group=entry.get("group"),
                    size=entry.get("size"),
                    published_at=entry.get("published"),
                    page_url=entry.get("page"),
                )
                candidates = self._candidates(entry["links"])
            except (KeyError, TypeError, ValueError) as exc:
                self.log.warning("entrée de catalogue ignorée (%s)", type(exc).__name__)
                continue
            key = (release.ref, edition_key(release))
            known = entries.setdefault(key, (release, candidates))
            if known != (release, candidates):
                ambiguous.add(key)
        if ambiguous:
            self.log.warning("%d éditions ambiguës refusées (même référence)", len(ambiguous))
        for key in ambiguous:
            del entries[key]
        self._releases = [release for release, _ in entries.values()]
        self._links = {key: candidates for key, (_, candidates) in entries.items()}
        self._loaded_at = time.monotonic()

    def _candidates(self, links: list) -> list[Candidate]:
        """Un lien illisible est écarté seul ; l'entrée, si aucun ne reste."""
        found, refused = [], None
        for link in links:
            try:
                found.append(Candidate.model_validate(link))
            except ValueError as exc:
                refused = exc
        if refused is not None:
            if not found:
                raise refused
            self.log.warning("lien de catalogue ignoré (%s)", type(refused).__name__)
        return found

    async def initialize(self) -> None:
        await self._load()

    async def search(self, query: SearchQuery) -> list[Release]:
        await self._load()
        media = query.media
        wanted = [normalize_title(query.text)] if query.text else []
        if media:
            wanted += [normalize_title(t) for t in media.all_titles()]
        wanted = [w for w in wanted if w]
        found = []
        for release in self._releases:
            by_id = media is not None and (
                (media.imdb_id and release.imdb_id == media.imdb_id)
                or (media.tmdb_id and release.tmdb_id == media.tmdb_id)
            )
            title = normalize_title(release.title)
            if by_id or any(w == title or w in title for w in wanted):
                found.append(release)
        return found

    async def recent(self, limit: int) -> list[Release]:
        await self._load()
        ordered = sorted(
            self._releases,
            key=lambda r: r.published_at.timestamp() if r.published_at else 0,
            reverse=True,
        )
        return ordered[:limit]

    async def details(self, release: Release) -> Release:
        """L'entrée telle que le catalogue la décrit maintenant."""
        await self._load()
        wanted = (release.ref, edition_key(release))
        return next((r for r in self._releases if (r.ref, edition_key(r)) == wanted), release)

    async def get_links(self, release: Release) -> list[Candidate]:
        current = await self.details(release)
        if substituted(release.size, current.size):
            return []  # même référence, autre fichier : une nouvelle recherche est due
        return list(self._links.get((release.ref, edition_key(release)), []))
