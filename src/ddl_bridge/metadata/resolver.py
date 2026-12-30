"""IMDb/TMDB → titres et année. TMDB (avec clé) d'abord, Wikidata puis Cinemeta
(sans clé, désactivables) pour compléter ou prendre le relais. Chaque source est
isolée des pannes des autres ; les réponses sont mises en cache localement.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from contextvars import Context
from urllib.parse import urlsplit

from ddl_bridge.aio import Flights
from ddl_bridge.db.database import Database
from ddl_bridge.language import DEFAULT_SEARCH_LANGUAGE
from ddl_bridge.metadata import wikidata
from ddl_bridge.net.http import DomainLimiter, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.sdk.contracts import Media, MediaType

log = logging.getLogger("ddl_bridge.metadata")


METADATA_FORMAT = 3  # à incrémenter quand le contenu d'une réponse change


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


# Une réponse amputée par une panne est gardée peu de temps : elle sera complétée.
PARTIAL_TTL = 300
SOURCE_TIMEOUT = 5.0
DEFAULT_BUDGET = 8.0
SOURCE_ORDER = ("tmdb", "wikidata", "cinemeta")  # de la plus fiable à la moins


class Unavailable(Exception):
    """Le service n'a pas répondu à la question : ni trouvé, ni absent."""


def merge(first: Media, second: Media) -> Media:
    """``second``, moins fiable, ne fait que compléter ``first``. Un identifiant
    contradictoire désigne une autre œuvre : rien n'en est repris."""
    for name in ("imdb_id", "tmdb_id"):
        mine, theirs = getattr(first, name), getattr(second, name)
        if mine and theirs and mine != theirs:
            return first
    update: dict = {
        name: getattr(second, name)
        for name in (
            "imdb_id",
            "tmdb_id",
            "title",
            "year",
            "original_title",
            "original_language",
            "english_title",
        )
        if not getattr(first, name) and getattr(second, name)
    }
    titles = {normalize_title(t) or t: t for t in (*second.titles, *first.titles) if t}
    titles.update({normalize_title(t) or t: t for t in first.titles})
    ordered = [normalize_title(t) or t for t in (*first.titles, *second.titles)]
    update["titles"] = tuple(titles[key] for key in dict.fromkeys(ordered))[:10]
    update["localized"] = {**second.localized, **first.localized}
    provenance = [p for p in (first.provenance, second.provenance) if p]
    update["provenance"] = "+".join(provenance)
    return first.model_copy(update=update)


def _lacking(media: Media, language: str) -> bool:
    """Reste-t-il à apprendre ce qu'une source de titres peut dire ?"""
    primary = language.split("-")[0]
    translated = media.original_language == primary or any(
        tag.split("-")[0] == primary for tag in media.localized
    )
    return not (media.title and media.original_title and media.year and translated)


class MetadataResolver:
    def __init__(
        self,
        db: Database,
        limiter: DomainLimiter,
        *,
        tmdb_url: str = "",
        tmdb_api_key: str = "",
        cinemeta_url: str = "",
        wikidata_url: str = "",
        wikidata_user_agent: str = "ddl-bridge",
        ttl: int = 7 * 86400,
        language: str = DEFAULT_SEARCH_LANGUAGE,
        budget: float = DEFAULT_BUDGET,
    ) -> None:
        self.language = language  # demandée à TMDB
        self.db = db
        self.ttl = ttl
        self.budget = budget
        self.tmdb_url = tmdb_url.rstrip("/")
        self.tmdb_api_key = tmdb_api_key
        self.cinemeta_url = cinemeta_url.rstrip("/")
        self.wikidata_url = wikidata_url
        self.wikidata_user_agent = wikidata_user_agent
        urls = (self.tmdb_url, self.cinemeta_url, self.wikidata_url)
        hosts = tuple(urlsplit(u).hostname or "" for u in urls if u)
        # Cinemeta redirige vers son domaine de cache.
        self.http = SafeHttp(
            HostPolicy(allowed_domains=(*hosts, "strem.io")), limiter, timeout=SOURCE_TIMEOUT
        )
        self.failures: dict[str, str] = {}  # source → dernier échec (nom seulement)
        self._flights: Flights[Media] = Flights()

    async def close(self) -> None:
        await self._flights.close()
        await self.http.close()

    def sources(self) -> tuple[str, ...]:
        enabled = {
            "tmdb": bool(self.tmdb_api_key),
            "wikidata": bool(self.wikidata_url),
            "cinemeta": bool(self.cinemeta_url),
        }
        return tuple(name for name in SOURCE_ORDER if enabled[name])

    def status(self) -> dict:
        return {"sources": list(self.sources()), "last_failures": dict(self.failures)}

    async def resolve(
        self, media_type: MediaType, imdb_id: str | None, tmdb_id: int | None
    ) -> Media:
        """Ne lève pas : au pire, les seuls identifiants de la demande."""
        # Les réglages qui changent la réponse font partie de la clé.
        sources = "".join(name[0] for name in self.sources())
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
        # Contexte neuf : ces échanges ne sont pas ceux d'une source.
        found, _ = await self._flights.run(key, lambda: self._gather(key, media), context=Context())
        return found

    async def _gather(self, key: str, media: Media) -> Media:
        """Les sources une à une, chacune isolée, dans un budget commun."""
        deadline = time.monotonic() + self.budget
        found: Media | None = None
        failed = False
        earliest: int | None = None  # années multiples chez Wikidata
        for name in self.sources():
            known = found or media
            if found is not None:
                if name == "cinemeta" and found.title and found.year:
                    continue
                if name == "wikidata" and not _lacking(found, self.language):
                    continue
            if name == "cinemeta" and not known.imdb_id:
                continue
            left = deadline - time.monotonic()
            if left <= 0:
                failed = True
                break
            try:
                answer = await asyncio.wait_for(self._ask(name, known), min(left, SOURCE_TIMEOUT))
            except Exception as exc:  # cette source seule échoue
                failed = True
                self.failures[name] = type(exc).__name__
                log.warning("métadonnées %s indisponibles (%s)", name, type(exc).__name__)
                continue
            self.failures.pop(name, None)
            if isinstance(answer, tuple):
                answer, earliest = answer
            if answer is None:
                continue
            found = answer if found is None else merge(found, answer)
        if found is None:
            return media  # rien n'est gardé : la prochaine demande réessaiera
        if not found.year and earliest:  # personne pour trancher : la première sortie
            found = found.model_copy(update={"year": earliest})
        ttl = min(self.ttl, PARTIAL_TTL) if failed else self.ttl
        self.db.execute(
            "INSERT OR REPLACE INTO kv (key, value, expires_at) VALUES (?, ?, ?)",
            (key, found.model_dump_json(), time.time() + ttl),
        )
        return found

    async def _ask(self, name: str, media: Media) -> Media | tuple[Media, int | None] | None:
        # La question ne porte que les identifiants : la réponse d'une source ne
        # doit rien devoir à une autre.
        asked = Media(type=media.type, imdb_id=media.imdb_id, tmdb_id=media.tmdb_id)
        if name == "tmdb":
            return await self._tmdb(asked)
        if name == "wikidata":
            return await wikidata.lookup(
                self.http, self.wikidata_url, self.wikidata_user_agent, asked
            )
        return await self._cinemeta(asked)

    async def _cinemeta(self, media: Media) -> Media | None:
        kind = "movie" if media.type == MediaType.MOVIE else "series"
        response = await self.http.get(f"{self.cinemeta_url}/meta/{kind}/{media.imdb_id}.json")
        if response.status == 404:
            return None
        if response.status != 200:
            raise Unavailable(f"HTTP {response.status}")
        meta = (response.json() or {}).get("meta") or {}
        title = meta.get("name")
        if not title:
            return None
        year = re.match(r"\d{4}", str(meta.get("year") or meta.get("releaseInfo") or ""))
        tmdb_id = meta.get("moviedb_id")
        if media.tmdb_id and tmdb_id and int(tmdb_id) != media.tmdb_id:
            return None  # identifiant contradictoire : une autre œuvre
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
        if response.status == 404:
            return {}
        if response.status != 200:
            raise Unavailable(f"HTTP {response.status}")
        return response.json()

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
