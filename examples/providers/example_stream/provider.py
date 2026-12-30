"""Exemple SDK 1.2 : une source pour la seule sortie Stream, à adresses directes.

Le plugin rend une adresse HTTP ou HLS que le lecteur ouvrira lui-même ; le
bridge ne la relaie pas. Les en-têtes nécessaires à la lecture ne sont remis au
lecteur que s'ils sont sans secret (User-Agent, Referer, Origin, Accept,
Accept-Language) : avec tout autre, la source n'est pas proposée. ``expires_at``
annonce la fin de validité d'une adresse temporaire.

Le catalogue est un fichier JSON : remplacer sa lecture par l'API de la source.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.providers.builtin.common import release_from_name
from ddl_bridge.sdk import (
    Candidate,
    HealthStatus,
    Provider,
    Release,
    SearchQuery,
    edition_key,
)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Path


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str  # identifiant stable de la fiche à la source, jamais une adresse
    name: str
    imdb_id: str | None = None
    url: str
    headers: dict[str, str] = {}
    expires_at: float | None = None


class ExampleStream(Provider):
    config_model = Config

    def _entries(self) -> dict[str, Entry]:
        data = json.loads(self.config.path.read_text(encoding="utf-8"))
        return {entry.ref: entry for entry in map(Entry.model_validate, data["releases"])}

    def _release(self, entry: Entry) -> Release:
        release = release_from_name(entry.ref, entry.name)
        return release.model_copy(update={"imdb_id": entry.imdb_id})

    async def search(self, query: SearchQuery) -> list[Release]:
        titles = list(query.media.all_titles()) if query.media else []
        if query.text:
            titles.append(query.text)
        wanted = {normalize_title(t) for t in titles if t}
        imdb_id = query.media.imdb_id if query.media else None
        found = []
        for entry in self._entries().values():
            release = self._release(entry)
            if not (
                (imdb_id and release.imdb_id == imdb_id) or normalize_title(release.title) in wanted
            ):
                continue
            if query.season is not None and release.season != query.season:
                continue
            if (
                query.episode is not None
                and release.episodes
                and query.episode not in release.episodes
            ):
                continue
            found.append(release)
        return found

    async def get_links(self, release: Release) -> list[Candidate]:
        # Relire la source et vérifier que la fiche est toujours cette édition.
        entry = self._entries().get(release.ref)
        if entry is None or edition_key(self._release(entry)) != edition_key(release):
            return []
        return [Candidate(url=entry.url, headers=entry.headers, expires_at=entry.expires_at)]

    async def healthcheck(self) -> HealthStatus:
        found = self.config.path.is_file()
        return HealthStatus(ok=found, detail="" if found else "catalogue absent")
