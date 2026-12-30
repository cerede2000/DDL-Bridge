"""Wikidata : titres original, français et anglais sans clé. La requête est celle
d'un identifiant exact (IMDb ou TMDB) ; rien n'est cherché par le nom.

Approche adaptée de DDLArr Suite (MIT), ``indexer/src/utils/imdb.ts`` au commit
76e9982 ; voir ``docs/ETUDE-DDLARR.md``.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

from ddl_bridge.net.http import SafeHttp
from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.sdk.contracts import Media, MediaType

MAX_ROWS = 300
MAX_BYTES = 512 * 1024
MAX_ALIASES = 4
_LANGUAGES = ("fr", "en")
# Ce que chaque variable ramène : une branche par propriété, pour que plusieurs
# titres et alias ne se multiplient pas entre eux comme avec des OPTIONAL.
_BRANCHES = (
    '{ ?item wdt:P1476 ?value BIND("title" AS ?kind) }',
    '{ ?item wdt:P364/wdt:P218 ?value BIND("language" AS ?kind) }',
    '{ ?item rdfs:label ?value FILTER(lang(?value) IN ("fr","en")) BIND("label" AS ?kind) }',
    '{ ?item skos:altLabel ?value FILTER(lang(?value) IN ("fr","en")) BIND("alias" AS ?kind) }',
    '{ ?item wdt:P577 ?value BIND("date" AS ?kind) }',
    '{ ?item wdt:P580 ?value BIND("date" AS ?kind) }',
    '{ ?item wdt:P345 ?value BIND("imdb" AS ?kind) }',
    '{ ?item wdt:P4947 ?value BIND("tmdb_movie" AS ?kind) }',
    '{ ?item wdt:P4983 ?value BIND("tmdb_series" AS ?kind) }',
    "{ ?article schema:about ?item ; schema:name ?value ; schema:isPartOf "
    "?site FILTER(?site IN (<https://fr.wikipedia.org/>, <https://en.wikipedia.org/>)) "
    'BIND("article" AS ?kind) }',
)


def build_query(media: Media) -> str | None:
    """None sans identifiant de forme reconnue : rien n'est interpolé d'autre."""
    movie = media.type == MediaType.MOVIE
    if media.imdb_id and re.fullmatch(r"tt\d{7,10}", media.imdb_id):
        anchor = f'?item wdt:P345 "{media.imdb_id}" .'
    elif media.tmdb_id and media.tmdb_id > 0:
        anchor = f'?item wdt:{"P4947" if movie else "P4983"} "{int(media.tmdb_id)}" .'
    else:
        return None
    union = " UNION ".join(_BRANCHES)
    return f"SELECT ?item ?kind ?value WHERE {{ {anchor} {union} }} LIMIT {MAX_ROWS}"


def _bare(article: str) -> str:
    """« Heat (film, 1995) » : la précision de Wikipédia n'est pas le titre."""
    return re.sub(r"\s*\([^()]*\)$", "", article).strip()


def _collect(rows: list) -> dict[str, list[tuple[str, str]]]:
    found: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        kind, value = row["kind"]["value"], row["value"]
        entry = (str(value["value"]).strip(), str(value.get("xml:lang", "")))
        if entry[0] and entry not in found.setdefault(kind, []):
            found[kind].append(entry)
    return found


def _alias(value: str) -> bool:
    """Un sigle (« LOTR ») reconnaîtrait n'importe quoi."""
    return len(normalize_title(value)) >= 4 and not (value.isupper() and " " not in value)


def interpret(media: Media, data: object) -> tuple[Media, int | None] | None:
    """La réponse SPARQL en ``Media`` ; None si l'œuvre n'y est pas, ou si la
    réponse désigne deux éléments (identifiant ambigu), un autre type ou un autre
    identifiant. La seconde valeur est la première année connue quand les sorties
    s'étalent sur plusieurs : le ``Media`` n'en affirme alors aucune."""
    rows = data["results"]["bindings"]  # type: ignore[index]
    if not rows or len({row["item"]["value"] for row in rows}) != 1:
        return None
    found = _collect(rows)
    movie = media.type == MediaType.MOVIE
    mine, other = ("tmdb_movie", "tmdb_series") if movie else ("tmdb_series", "tmdb_movie")
    if other in found and mine not in found:
        return None  # un film demandé, une série trouvée, ou l'inverse

    def labelled(kind: str, language: str) -> str | None:
        return next((v for v, lang in found.get(kind, []) if lang == language), None)

    names: dict[str, str] = {}
    for language in _LANGUAGES:
        # Certains éléments n'ont aucun libellé : le nom de l'article en tient lieu.
        article = labelled("article", language)
        if name := labelled("label", language) or (_bare(article) if article else None):
            names[language] = name
    languages = {v for v, _ in found.get("language", [])}
    original_language = next(iter(languages)) if len(languages) == 1 else None
    original = None
    if original_language:
        titles = [v for v, lang in found.get("title", []) if lang == original_language]
        # Plusieurs titres (travail, renommage) : aucun n'est tenu pour sûr.
        original = titles[0] if len(titles) == 1 else names.get(original_language)
    english, french = names.get("en"), names.get("fr")
    # Deux graphies qui ne diffèrent que par les accents ou la ponctuation ne
    # prennent qu'une place. Un titre non latin se normalise en vide : gardé tel quel.
    aliases = [v for v, _ in found.get("alias", []) if _alias(v)]
    distinct: dict[str, str] = {}
    for value in (english, original, french):
        if value:
            distinct.setdefault(normalize_title(value) or value, value)
    limit = len(distinct) + MAX_ALIASES
    for value in aliases:
        if len(distinct) < limit:
            distinct.setdefault(normalize_title(value) or value, value)
    titles_ = tuple(distinct.values())
    title = english or original or french
    if title is None:
        return None
    years = [int(v[:4]) for v, _ in found.get("date", []) if re.match(r"(18|19|20)\d\d-", v)]
    identifiers: dict = {}
    for kind, name in (("imdb", "imdb_id"), (mine, "tmdb_id")):
        values = {v for v, _ in found.get(kind, [])}
        asked = getattr(media, name)
        if asked and values and str(asked) not in values:
            return None  # l'élément désigne une autre œuvre
        if len(values) != 1:
            continue
        value = next(iter(values))
        if name == "imdb_id" and re.fullmatch(r"tt\d{7,10}", value):
            identifiers[name] = value
        elif name == "tmdb_id" and value.isdigit():
            identifiers[name] = int(value)
    answer = media.model_copy(
        update={
            "imdb_id": media.imdb_id or identifiers.get("imdb_id"),
            "tmdb_id": media.tmdb_id or identifiers.get("tmdb_id"),
            "title": title,
            "titles": titles_,
            "original_title": original,
            "original_language": original_language,
            "english_title": english,
            # Une langue sans région : aucune variante régionale n'est supposée.
            "localized": {tag: names[tag] for tag in _LANGUAGES if tag in names},
            "year": years[0] if len(set(years)) == 1 else None,
            "provenance": "wikidata",
        }
    )
    return answer, min(years) if len(set(years)) > 1 else None


async def lookup(
    http: SafeHttp, url: str, user_agent: str, media: Media
) -> tuple[Media, int | None] | None:
    """``http.get`` peut lever ; un statut autre que 200 aussi."""
    query = build_query(media)
    if query is None:
        return None
    response = await http.get(
        f"{url}?{urlencode({'query': query, 'format': 'json'})}",
        headers={"Accept": "application/sparql-results+json", "User-Agent": user_agent},
        max_bytes=MAX_BYTES,
    )
    if response.status != 200:
        raise LookupError(f"HTTP {response.status}")
    return interpret(media, response.json())
