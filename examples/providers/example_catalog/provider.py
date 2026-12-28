"""Exemple de fournisseur externe : lit un CSV ``name;url`` monté dans /config.

Il n'importe que le SDK public (``ddl_bridge.sdk``) et l'analyseur de noms.
"""

from __future__ import annotations

import csv
import hashlib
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


class CsvConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Path


def _ref(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:16]


class CsvCatalogProvider(Provider):
    config_model = CsvConfig

    def _rows(self) -> list[tuple[Release, str]]:
        with self.config.path.open(encoding="utf-8", newline="") as handle:
            return [
                # La référence suit le lien, pas la position de la ligne.
                (release_from_name(_ref(row["url"]), row["name"]), row["url"])
                for row in csv.DictReader(handle, delimiter=";")
                if row.get("name") and row.get("url")
            ]

    async def search(self, query: SearchQuery) -> list[Release]:
        titles = list(query.media.all_titles()) if query.media else []
        if query.text:
            titles.append(query.text)
        wanted = {normalize_title(t) for t in titles if t}
        return [release for release, _ in self._rows() if normalize_title(release.title) in wanted]

    async def recent(self, limit: int) -> list[Release]:
        return [release for release, _ in self._rows()][-limit:]

    async def get_links(self, release: Release) -> list[Candidate]:
        # Seulement l'édition demandée : référence et champs d'édition.
        wanted = (release.ref, edition_key(release))
        return [
            Candidate(url=url)
            for item, url in self._rows()
            if (item.ref, edition_key(item)) == wanted
        ]

    async def healthcheck(self) -> HealthStatus:
        found = self.config.path.is_file()
        return HealthStatus(ok=found, detail="" if found else "fichier CSV absent")
