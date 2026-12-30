"""Exemple SDK 1.2 : un catalogue dont les liens passent par des pages
intermédiaires, sans client de débrideur ni clé dans le plugin.

Deux parcours, les mêmes objets :

* **déclaratif** (à préférer) : ``get_links`` rend des candidats
  ``kind="redirector"`` ; le noyau lit la page par l'API officielle du
  débrideur, retient le fichier de l'édition et remet le lien ;
* **préqualification** (``verify_on_search``) : le plugin consulte
  ``context.debrid`` pour écarter avant publication ce qui n'est pas
  disponible. Le noyau refait ses contrôles ensuite.

Le catalogue est un fichier JSON : remplacer sa lecture par l'API ou les pages
de la source. Il n'importe que ``ddl_bridge.sdk`` et l'analyseur de noms.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.providers.builtin.common import release_from_name
from ddl_bridge.sdk import (
    Candidate,
    DebridSource,
    HealthStatus,
    Inspection,
    Provider,
    Release,
    SearchQuery,
    contradiction,
    edition_key,
)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Path
    verify_on_search: bool = False


class Mirror(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    kind: Literal["standard", "redirector"] = "redirector"
    package: str = ""  # édition découpée : mêmes package et parts_total
    part: int | None = None
    parts_total: int | None = None


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str  # identifiant stable de la fiche à la source, jamais une adresse
    name: str
    imdb_id: str | None = None
    mirrors: list[Mirror]


# Ce qui ne changera pas en réessayant : le miroir ne sert pas cette édition.
DEFINITIVE = frozenset({"not_found", "unsupported_host", "ambiguous", "denied"})


class ExampleDebrid(Provider):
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
            if self.config.verify_on_search:
                release = await self._verified(entry, release)
                if release is None:
                    continue
            found.append(release)
        return found

    async def _verified(self, entry: Entry, release: Release) -> Release | None:
        """La release avec la taille réelle du fichier ; None si aucun miroir ne
        la sert. Un miroir impossible à vérifier la conserve : le noyau signale
        un bilan partiel, jamais un résultat vide."""
        debrid = self.context.debrid
        if debrid is None:  # noyau plus ancien, ou instance non autorisée
            return release
        uncertain = False
        for mirror in entry.mirrors:
            result: Inspection = await debrid.inspect(
                DebridSource(
                    release_ref=release.ref,
                    origin_ref=_mirror_id(mirror.url),
                    kind=mirror.kind,
                    url=mirror.url,
                    package=mirror.package,
                    part=mirror.part,
                    parts_total=mirror.parts_total,
                ),
                intent="search",
            )
            if result.state == "ready":
                for file in result.files:
                    # Le fichier annoncé doit être cette édition.
                    if file.available and not contradiction(release, file.filename):
                        return release.model_copy(update={"size": file.size})
            elif result.state not in DEFINITIVE:
                uncertain = True
                if result.state in ("disabled", "rate_limited", "authentication_required"):
                    break  # touche le compte : inutile d'essayer les autres miroirs
        return release if uncertain else None

    async def recent(self, limit: int) -> list[Release]:
        return [self._release(entry) for entry in list(self._entries().values())[-limit:]]

    async def get_links(self, release: Release) -> list[Candidate]:
        # Relire la source et vérifier que la fiche est toujours cette édition.
        entry = self._entries().get(release.ref)
        if entry is None or edition_key(self._release(entry)) != edition_key(release):
            return []
        return [Candidate.model_validate(mirror.model_dump()) for mirror in entry.mirrors]

    async def healthcheck(self) -> HealthStatus:
        found = self.config.path.is_file()
        return HealthStatus(ok=found, detail="" if found else "catalogue absent")


def _mirror_id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:32]
