"""IMDb/TMDB → titres et année. TMDB est optionnel ; Cinemeta (sans clé) sert de
repli désactivable. Les réponses sont mises en cache localement.
"""

from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlsplit

from ddl_bridge.db.database import Database
from ddl_bridge.language import DEFAULT_SEARCH_LANGUAGE
from ddl_bridge.net.http import DomainLimiter, FetchError, SafeHttp
from ddl_bridge.net.safety import BlockedDestination, HostPolicy
from ddl_bridge.sdk.contracts import Media, MediaType

log = logging.getLogger("ddl_bridge.metadata")


METADATA_FORMAT = 2  # à incrémenter quand le contenu d'une réponse change


def _translations(
    details: dict, name: str, original: str | None, original_language: str | None
) -> tuple[dict[str, str], str | None]:
    """(titre par « langue-RÉGION », titre anglais) d'après ``translations``."""
    localized: dict[str, str] = {}
    english: dict[str, str] = {}
    for entry in (details.get("translations") or {}).get("translations", []):
        code, region = entry.get("iso_639_1"), entry.get("iso_3166_1")
        if not code or not region:
            continue
        # Vide dans la langue d'origine : le titre y est le titre original.
        title = (entry.get("data") or {}).get(name) or (
            original if code == original_language else None
        )
        if not title:
            continue
        localized[f"{code}-{region}"] = title
        if code == "en":
            english[region] = title
    wanted = english.get("US") or english.get("GB") or next(iter(english.values()), None)
    if wanted is None and original_language == "en":
        wanted = original
    return localized, wanted


def normalize_imdb(value: str | None) -> str | None:
    if not value:
        return None
    match = re.fullmatch(r"(?:tt)?(\d{5,10})", value.strip())
    return f"tt{match.group(1).zfill(7)}" if match else None


class MetadataResolver:
    def __init__(
        self,
        db: Database,
        limiter: DomainLimiter,
        *,
        tmdb_url: str = "",
        tmdb_api_key: str = "",
        cinemeta_url: str = "",
        ttl: int = 7 * 86400,
        language: str = DEFAULT_SEARCH_LANGUAGE,
    ) -> None:
        self.language = language  # demandée à TMDB
        self.db = db
        self.ttl = ttl
        self.tmdb_url = tmdb_url.rstrip("/")
        self.tmdb_api_key = tmdb_api_key
        self.cinemeta_url = cinemeta_url.rstrip("/")
        hosts = tuple(urlsplit(u).hostname or "" for u in (self.tmdb_url, self.cinemeta_url) if u)
        # Cinemeta redirige vers son domaine de cache.
        self.http = SafeHttp(HostPolicy(allowed_domains=(*hosts, "strem.io")), limiter, timeout=5.0)

    async def close(self) -> None:
        await self.http.close()

    async def resolve(
        self, media_type: MediaType, imdb_id: str | None, tmdb_id: int | None
    ) -> Media:
        # Les réglages qui changent la réponse font partie de la clé.
        sources = ("t" if self.tmdb_api_key else "") + ("c" if self.cinemeta_url else "")
        key = (
            f"meta:{METADATA_FORMAT}:{sources}:{self.language}:"
            f"{media_type}:{imdb_id or ''}:{tmdb_id or ''}"
        )
        row = self.db.fetchone(
            "SELECT value FROM kv WHERE key = ? AND expires_at > ?", (key, time.time())
        )
        if row:
            return Media.model_validate_json(row["value"])
        media = Media(type=media_type, imdb_id=imdb_id, tmdb_id=tmdb_id)
        found = None
        try:
            if self.tmdb_api_key:
                found = await self._tmdb(media)
            if found is None and self.cinemeta_url and imdb_id:
                found = await self._cinemeta(media)
        except (FetchError, BlockedDestination, ValueError, KeyError, TypeError) as exc:
            log.warning("métadonnées indisponibles (%s)", type(exc).__name__)
            return media
        if found is None:
            return media
        self.db.execute(
            "INSERT OR REPLACE INTO kv (key, value, expires_at) VALUES (?, ?, ?)",
            (key, found.model_dump_json(), time.time() + self.ttl),
        )
        return found

    async def _cinemeta(self, media: Media) -> Media | None:
        kind = "movie" if media.type == MediaType.MOVIE else "series"
        response = await self.http.get(f"{self.cinemeta_url}/meta/{kind}/{media.imdb_id}.json")
        if response.status != 200:
            return None
        meta = (response.json() or {}).get("meta") or {}
        title = meta.get("name")
        if not title:
            return None
        year = re.match(r"\d{4}", str(meta.get("year") or meta.get("releaseInfo") or ""))
        tmdb_id = meta.get("moviedb_id")
        return media.model_copy(
            update={
                "title": title,
                "titles": (title,),
                # Cinemeta ne traduit pas : ni langue, ni titre original connus.
                "provenance": "cinemeta",
                "year": int(year.group(0)) if year else None,
                "tmdb_id": media.tmdb_id or (int(tmdb_id) if tmdb_id else None),
            }
        )

    async def _tmdb_get(self, path: str, **params: str) -> dict:
        query = "&".join(f"{k}={v}" for k, v in params.items())
        url = f"{self.tmdb_url}{path}?{query}"
        headers = {"Accept": "application/json"}
        if len(self.tmdb_api_key) > 40:  # jeton de lecture v4
            headers["Authorization"] = f"Bearer {self.tmdb_api_key}"
        else:
            url += f"&api_key={self.tmdb_api_key}"
        response = await self.http.get(url, headers=headers)
        return response.json() if response.status == 200 else {}

    async def _tmdb(self, media: Media) -> Media | None:
        movie = media.type == MediaType.MOVIE
        kind = "movie" if movie else "tv"
        tmdb_id = media.tmdb_id
        if tmdb_id is None and media.imdb_id:
            found = await self._tmdb_get(f"/find/{media.imdb_id}", external_source="imdb_id")
            results = found.get("movie_results" if movie else "tv_results") or []
            tmdb_id = results[0]["id"] if results else None
        if tmdb_id is None:
            return None
        details = await self._tmdb_get(
            f"/{kind}/{int(tmdb_id)}",
            language=self.language,
            append_to_response="alternative_titles,external_ids,translations",
        )
        if not details:
            return None
        name = "title" if movie else "name"
        original = details.get("original_title" if movie else "original_name")
        original_language = details.get("original_language")
        localized, english = _translations(details, name, original, original_language)
        # TMDB répond le titre original quand la traduction manque : ne le tenir
        # pour celui de la langue demandée que s'il en diffère.
        asked = details.get(name)
        if asked and (asked != original or self.language.startswith(f"{original_language}-")):
            localized.setdefault(self.language, asked)
        french = localized.get("fr-FR")
        alternatives = details.get("alternative_titles") or {}
        others = [
            a.get("title")
            for a in alternatives.get("titles" if movie else "results", [])
            if a.get("iso_3166_1") in ("FR", "US", "GB", "CA", "BE")
        ]
        # La liste que reçoit tout plugin reste celle des versions précédentes ;
        # les autres langues sont dans ``localized``.
        titles = tuple(dict.fromkeys(t for t in (english, original, french, *others) if t))[:8]
        date = details.get("release_date" if movie else "first_air_date") or ""
        return media.model_copy(
            update={
                "tmdb_id": int(tmdb_id),
                "imdb_id": media.imdb_id
                or normalize_imdb((details.get("external_ids") or {}).get("imdb_id")),
                # Les Arr reconnaissent surtout le titre anglais ou original.
                "title": english or original or french or asked,
                "titles": titles,
                "original_title": original,
                "original_language": original_language,
                "english_title": english,
                "localized": localized,
                "provenance": "tmdb",
                "year": int(date[:4]) if date[:4].isdigit() else None,
            }
        )
