"""Exemple SDK 1.2 : une source pour la seule sortie Download.

Le plugin rend des liens d'hébergeur. Le noyau contrôle l'hébergeur d'après les
capacités de RDT Client, signe le NZB de liaison et remet le lien à RDT : le
plugin ne parle ni à RDT ni au débrideur.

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
    links: list[str]  # un lien par miroir ; une archive découpée a package/part


class ExampleDownload(Provider):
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

    async def recent(self, limit: int) -> list[Release]:
        return [self._release(entry) for entry in list(self._entries().values())[-limit:]]

    async def get_links(self, release: Release) -> list[Candidate]:
        # Relire la source et vérifier que la fiche est toujours cette édition.
        entry = self._entries().get(release.ref)
        if entry is None or edition_key(self._release(entry)) != edition_key(release):
            return []
        return [Candidate(url=url, package=str(number)) for number, url in enumerate(entry.links)]

    async def healthcheck(self) -> HealthStatus:
        found = self.config.path.is_file()
        return HealthStatus(ok=found, detail="" if found else "catalogue absent")
