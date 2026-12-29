"""Internet Archive. Seuls les éléments sous licence libre, d'une collection
choisie ou d'une liste d'identifiants autorisés sont retenus.

API : ``/advancedsearch.php`` et ``/metadata/{identifiant}``.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlencode

from pydantic import BaseModel, ConfigDict

from ddl_bridge.net.http import FetchError
from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.providers.builtin.common import release_from_name
from ddl_bridge.sdk import (
    Candidate,
    MediaType,
    Provider,
    ProviderError,
    Release,
    SearchOutcome,
    SearchQuery,
)

_OPEN_LICENSE = ("creativecommons.org/publicdomain", "creativecommons.org/licenses")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
_FORMATS = ("h.264", "h.264 ia", "mpeg4", "512kb mpeg4", "matroska", "webm")
_EXTENSIONS = (".mp4", ".mkv", ".webm", ".m4v")


class InternetArchiveConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = "https://archive.org"
    require_open_license: bool = True
    collections: tuple[str, ...] = ()  # collections acceptées sans licence explicite
    identifiers: tuple[str, ...] = ()  # éléments explicitement autorisés
    max_items: int = 5


class InternetArchiveProvider(Provider):
    config_model = InternetArchiveConfig

    def _selection(self) -> str:
        clauses = []
        if self.config.require_open_license:
            clauses.append("licenseurl:(*creativecommons.org*)")
        clauses += [f"collection:({c})" for c in self.config.collections if _ID_RE.match(c)]
        clauses += [f"identifier:({i})" for i in self.config.identifiers if _ID_RE.match(i)]
        if not clauses:
            raise ProviderError("aucune sélection autorisée configurée")
        return "(" + " OR ".join(clauses) + ")"

    def _allowed(self, identifier: str, metadata: dict) -> bool:
        if identifier in self.config.identifiers:
            return True
        license_url = str(metadata.get("licenseurl") or "")
        if self.config.require_open_license and any(x in license_url for x in _OPEN_LICENSE):
            return True
        collections = metadata.get("collection") or []
        if isinstance(collections, str):
            collections = [collections]
        return bool(set(collections) & set(self.config.collections))

    async def _identifiers(self, clause: str, sort: str, rows: int) -> list[str]:
        query = urlencode(
            [
                ("q", f"mediatype:(movies) AND {self._selection()}{clause}"),
                ("fl[]", "identifier"),
                ("sort[]", sort),
                ("rows", str(rows)),
                ("output", "json"),
            ]
        )
        response = await self.http.get(f"{self.config.base_url}/advancedsearch.php?{query}")
        if response.status != 200:
            raise ProviderError(f"recherche indisponible (HTTP {response.status})")
        docs = response.json().get("response", {}).get("docs", [])
        return [d["identifier"] for d in docs if _ID_RE.match(d.get("identifier", ""))]

    async def _releases(self, identifier: str) -> list[Release] | None:
        """None : la fiche n'a pas pu être lue (à ne pas confondre avec vide)."""
        try:
            response = await self.http.get(f"{self.config.base_url}/metadata/{identifier}")
        except FetchError as exc:
            self.log.warning("fiche illisible (%s)", type(exc).__name__)
            return None
        if response.status != 200:
            return None
        data = response.json()
        metadata = data.get("metadata") or {}
        if not metadata or not self._allowed(identifier, metadata):
            return []
        title = str(metadata.get("title") or identifier)
        year_match = re.search(
            r"\b(?:19|20)\d{2}\b", str(metadata.get("year") or metadata.get("date") or "")
        )
        releases = []
        for item in data.get("files", []):
            name = str(item.get("name") or "")
            if not name.lower().endswith(_EXTENSIONS):
                continue
            if str(item.get("format", "")).lower() not in _FORMATS:
                continue
            height = int(float(item.get("height") or 0))
            resolution = next((f"{h}p" for h in (2160, 1080, 720, 480) if height >= h * 0.9), None)
            releases.append(
                release_from_name(
                    f"{identifier}/{name}",
                    name.rsplit(".", 1)[0],
                    title=title,
                    type=MediaType.MOVIE,
                    year=int(year_match.group(0)) if year_match else None,
                    resolution=resolution,
                    size=item.get("size"),
                    published_at=metadata.get("publicdate"),
                    page_url=f"{self.config.base_url}/details/{identifier}",
                    data={"identifier": identifier, "file": name},
                )
            )
        return releases

    async def search(self, query: SearchQuery) -> list[Release] | SearchOutcome:
        if query.media_type == MediaType.SERIES:
            return []  # pas de numérotation d'épisodes fiable
        # Titre de la langue demandée en tête : la requête n'en garde que trois.
        titles = list(query.titles_by_preference()) if query.media else []
        if query.text:
            titles.append(query.text)
        cleaned = [normalize_title(t) for t in titles]
        cleaned = list(dict.fromkeys(t for t in cleaned if t))[:3]
        if not cleaned:
            return []
        clause = " AND (" + " OR ".join(f'title:("{t}")' for t in cleaned) + ")"
        releases: list[Release] = []
        identifiers = await self._identifiers(clause, "downloads desc", self.config.max_items)
        unread = 0
        for identifier in identifiers:
            found = await self._releases(identifier)
            unread += found is None
            releases += found or []
        if unread and unread == len(identifiers):
            raise ProviderError("aucune fiche lisible")
        if unread:
            return SearchOutcome(status="partial", releases=releases)
        return releases

    async def recent(self, limit: int) -> list[Release]:
        releases: list[Release] = []
        for identifier in await self._identifiers(
            "", "publicdate desc", min(limit, self.config.max_items)
        ):
            releases += await self._releases(identifier) or []
        return releases[:limit]

    async def get_links(self, release: Release) -> list[Candidate]:
        identifier, name = release.data.get("identifier"), release.data.get("file")
        if not identifier or not name or not _ID_RE.match(identifier):
            return []
        url = f"{self.config.base_url}/download/{identifier}/{quote(name)}"
        return [Candidate(url=url, package="direct", filename=name, size=release.size)]
