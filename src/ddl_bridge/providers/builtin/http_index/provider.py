"""Parcours borné d'un serveur de fichiers autorisé (autoindex ou WebDAV)."""

from __future__ import annotations

import base64
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urljoin, urlsplit

from defusedxml import ElementTree
from pydantic import BaseModel, ConfigDict

from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.providers.builtin.common import release_from_name
from ddl_bridge.sdk import Candidate, Provider, ProviderError, Release, SearchQuery

VIDEO_EXTENSIONS = (".mkv", ".mp4", ".m4v", ".avi", ".webm", ".mov", ".ts", ".m3u8")


class HttpIndexConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str
    mode: Literal["autoindex", "webdav"] = "autoindex"
    username: str = ""
    password_file: Path | None = None
    max_depth: int = 3
    max_directories: int = 100
    max_files: int = 5000
    refresh_seconds: int = 900

    def derived_domains(self) -> list[str]:
        return [urlsplit(self.base_url).hostname or ""]


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


class HttpIndexProvider(Provider):
    config_model = HttpIndexConfig

    def __init__(self, context) -> None:
        super().__init__(context)
        self.base = self.config.base_url.rstrip("/") + "/"
        self._files: dict[str, tuple[Release, str]] = {}
        self._scanned_at = float("-inf")

    def _headers(self) -> dict[str, str]:
        if not self.config.username:
            return {}
        password = ""
        if self.config.password_file:
            password = self.config.password_file.read_text(encoding="utf-8").strip()
        token = base64.b64encode(f"{self.config.username}:{password}".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    async def _list(self, url: str) -> list[tuple[str, int | None, datetime | None]]:
        """(URL, taille, date) ; les dossiers se terminent par « / »."""
        if self.config.mode == "webdav":
            return await self._list_webdav(url)
        response = await self.http.get(url, headers=self._headers())
        if response.status != 200:
            raise ProviderError(f"index indisponible (HTTP {response.status})")
        parser = _Links()
        parser.feed(response.text())
        return [
            (urljoin(response.url, href), None, None)
            for href in parser.hrefs
            if not href.startswith(("?", "#"))
        ]

    async def _list_webdav(self, url: str):
        headers = {**self._headers(), "Depth": "1", "Content-Type": "application/xml"}
        response = await self.http.request("PROPFIND", url, headers=headers)
        if response.status != 207:
            raise ProviderError(f"WebDAV indisponible (HTTP {response.status})")
        entries = []
        for item in ElementTree.fromstring(response.body).iter("{DAV:}response"):
            href = item.findtext("{DAV:}href")
            if not href:
                continue
            target = urljoin(url, href)
            if item.find(".//{DAV:}collection") is not None and not target.endswith("/"):
                target += "/"
            length = item.findtext(".//{DAV:}getcontentlength")
            modified = item.findtext(".//{DAV:}getlastmodified")
            date = None
            if modified:
                try:
                    date = parsedate_to_datetime(modified)
                except ValueError:
                    date = None
            entries.append((target, int(length) if length and length.isdigit() else None, date))
        return entries

    async def _scan(self) -> None:
        if time.monotonic() - self._scanned_at < self.config.refresh_seconds:
            return
        files: dict[str, tuple[Release, str]] = {}
        queue, seen = [(self.base, 0)], {self.base}
        while queue and len(seen) <= self.config.max_directories:
            directory, depth = queue.pop(0)
            for url, size, date in await self._list(directory):
                if url in seen or not url.startswith(self.base):
                    continue  # jamais hors de la racine configurée
                seen.add(url)
                if url.endswith("/"):
                    if depth < self.config.max_depth:
                        queue.append((url, depth + 1))
                    continue
                filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
                if not filename.lower().endswith(VIDEO_EXTENSIONS):
                    continue
                ref = url[len(self.base) :]
                release = release_from_name(
                    ref, filename.rsplit(".", 1)[0], size=size, published_at=date
                )
                files[ref] = (release, url)
                if len(files) >= self.config.max_files:
                    break
        self._files = files
        self._scanned_at = time.monotonic()

    async def search(self, query: SearchQuery) -> list[Release]:
        await self._scan()
        media = query.media
        wanted = [normalize_title(t) for t in (media.all_titles() if media else ())]
        if query.text:
            wanted.append(normalize_title(query.text))
        return [
            release
            for release, _ in self._files.values()
            if any(w and w in normalize_title(release.title) for w in wanted)
        ]

    async def recent(self, limit: int) -> list[Release]:
        await self._scan()
        releases = [release for release, _ in self._files.values()]
        releases.sort(
            key=lambda r: r.published_at.timestamp() if r.published_at else 0, reverse=True
        )
        return releases[:limit]

    async def details(self, release: Release) -> Release:
        await self._scan()
        entry = self._files.get(release.ref)
        return entry[0] if entry else release

    async def get_links(self, release: Release) -> list[Candidate]:
        await self._scan()
        entry = self._files.get(release.ref)
        if not entry:
            return []
        url = entry[1]
        return [
            Candidate(
                url=url,
                package="direct",
                filename=unquote(url.rsplit("/", 1)[-1]),
                size=release.size,
                headers=self._headers(),
            )
        ]
