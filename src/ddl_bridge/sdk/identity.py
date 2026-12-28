"""Identité d'une édition, commune aux fournisseurs, au moteur, à la résolution
et à la remise RDT.

Deux fichiers différents ne doivent jamais partager une identité : tout ce qui
distingue une édition en fait partie. Les identifiants d'œuvre (IMDb, TMDB),
que le moteur complète après coup, n'en font pas partie.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

from ddl_bridge.parsing.release import parse_release
from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.sdk.contracts import Release

_WRAPPERS = re.compile(r"(\.html?)$|(\.part\d+\.rar|\.r\d{2}|\.z\d{2}|\.7z\.\d{3})$", re.IGNORECASE)
SIZE_TOLERANCE = 0.05  # écart de taille encore dû aux arrondis d'affichage

# Publicité de site placée devant le nom : « [ www.site.com ] », « site.to - ».
_SITE_PREFIX = re.compile(
    r"^\s*(?:\[[^\]]*\]|\{[^}]*\}|www\.[\w-]+\.[a-z]{2,6}|"
    r"[\w-]+\.(?:com|net|org|to|ws|cc|info|lol|site|xyz|biz)(?=[\s._]+-))[\s._-]*",
    re.IGNORECASE,
)
_IMDB_IN_NAME = re.compile(r"(?<![a-z0-9])tt(\d{7,8})(?![a-z0-9])", re.IGNORECASE)
_TMDB_IN_NAME = re.compile(r"tmdb(?:id)?[\s._\-=:]*(\d{1,8})(?![a-z0-9])", re.IGNORECASE)
# Mots qui ne changent pas l'œuvre désignée.
_FILLER = frozenset(
    (
        *("the", "a", "an", "le", "la", "les", "l", "un", "une"),
        *("of", "de", "du", "des", "and", "et"),
        *("extended", "unrated", "uncut", "remastered", "proper", "repack", "internal"),
        *("imax", "complete", "integrale", "edition", "directors", "director", "cut"),
        *("final", "version", "longue", "custom", "limited", "theatrical", "ultimate"),
        *("special", "collector", "anniversary", "restored", "hybrid"),
    )
)
_GENERIC = frozenset(
    (
        *("video", "movie", "film", "download", "sample", "stream"),
        *("playlist", "master", "index", "file", "media", "output"),
    )
)
_STUDIOS = frozenset(("marvel", "marvels", "disney", "disneys", "dc"))
_POSSESSIVE = re.compile(r"['’]s(?![^\W_])", re.IGNORECASE)
_ROMAN = {
    numeral: str(value)
    for value, numeral in enumerate(("ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"), 2)
}


def _join(parts: tuple) -> str:
    return "\x1f".join("" if p is None else str(p) for p in parts)


def edition_key(release: Release) -> str:
    """Ce qui distingue une édition des autres éditions d'une même référence."""
    return _join(
        (
            release.type,
            normalize_title(release.title),
            normalize_title(release.name),
            release.year,
            release.season,
            ",".join(map(str, release.episodes)),
            release.resolution,
            release.source,
            release.video_codec,
            release.audio_codec,
            release.hdr,
            ",".join(sorted(release.languages)),
            (release.group or "").lower(),
        )
    )


def release_identity(release: Release) -> str:
    """Identifiant stable d'une édition d'un fournisseur."""
    raw = _join((release.provider, release.ref, edition_key(release)))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def canonical(field: str, value: str | None) -> str | None:
    """« HEVC » → « x265 », « 4K » → « 2160p » : le vocabulaire de l'analyseur."""
    if not value:
        return value
    return getattr(parse_release(value), field) or value


def _is_tag(word: str) -> bool:
    found = parse_release(f"x.{word}")
    return any(
        (
            found.resolution,
            found.source,
            found.video_codec,
            found.audio_codec,
            found.hdr,
            found.languages,
        )
    )


def substituted(reference: int | None, current: int | None) -> bool:
    """Deux tailles connues trop différentes : ce n'est plus le même fichier."""
    if not reference or not current:
        return False
    return abs(reference - current) > SIZE_TOLERANCE * max(reference, current)


def _title_words(title: str) -> list[str]:
    title = _POSSESSIVE.sub("s", title)  # « Howl's » et « Howls »
    words = [_ROMAN.get(w, w) for w in normalize_title(title).split()]
    if len(words) > 1 and words[0] in _STUDIOS:
        words = words[1:]
    return [w for w in words if w not in _FILLER] or words


def _same_title(found: list[str], known: list[str], series: bool) -> bool:
    if "".join(found) == "".join(known):  # « Spider-Man » et « Spiderman »
        return True
    short, long = sorted((found, known), key=len)
    if not short:
        return False
    if long[: len(short)] == short:  # sous-titre ajouté ou omis, pas une suite
        extra = long[len(short) :]
        return series or not any(w.isdigit() and w != "1" for w in extra)
    # Numéro de saga intercalé : « Harry Potter 4 et la Coupe de feu ».
    return [w for w in long if not w.isdigit()] == short and not long[-1].isdigit()


def _other_title(release: Release, name: str, found, titles: Iterable[str]) -> bool:
    """Le nom est un nom de release complet qui désigne clairement une autre œuvre."""
    clues = (
        found.year,
        found.resolution,
        found.source,
        found.video_codec,
        found.audio_codec,
        found.languages,
        found.season is not None,
    )
    if sum(map(bool, clues)) < 2:
        return False  # nom opaque ou titre d'URL : il n'affirme rien
    words = _title_words(found.title)
    if not words or set(words) <= _GENERIC:
        return False
    if len(words) == 1 and len(words[0]) >= 8 and re.search(r"\d.*[a-z]|[a-z].*\d", words[0]):
        return False  # empreinte ou identifiant d'hébergeur
    own = parse_release(release.name).title
    known = [release.title, own, *release.aliases, *titles]
    series = release.type == "series"
    return not any(_same_title(words, _title_words(t), series) for t in known if t)


def _other_work(release: Release, name: str) -> str:
    """Identifiant d'œuvre écrit dans le nom et différent de celui de la release."""
    if release.imdb_id and (match := _IMDB_IN_NAME.search(name)):
        if int(match.group(1)) != int(release.imdb_id.removeprefix("tt")):
            return "imdb"
    if release.tmdb_id and (match := _TMDB_IN_NAME.search(name)):
        if int(match.group(1)) != release.tmdb_id:
            return "tmdb"
    return ""


def contradiction(release: Release, filename: str, titles: Iterable[str] = ()) -> str:
    """Champ par lequel un nom de fichier désigne une autre édition, sinon "".

    Un nom opaque ne dit rien : seule une valeur écrite et différente compte. Ce
    que le nom de la release dit lui-même n'est jamais une contradiction.
    ``titles`` : autres titres connus de l'œuvre (original, traductions).
    """
    name = filename
    while (shorter := _WRAPPERS.sub("", name)) != name:
        name = shorter
    while (shorter := _SITE_PREFIX.sub("", name)) != name and shorter:
        name = shorter
    if field_name := _other_work(release, name):
        return field_name
    found, own = parse_release(name), parse_release(release.name)
    complete = bool(found.resolution)  # un nom de release, pas un titre d'URL
    if (
        found.episodes
        and found.episodes != own.episodes
        and (
            release.type == "movie"
            or (release.episodes and not set(found.episodes) <= set(release.episodes))
        )
    ):
        return "episode"
    if found.season is not None and release.season is not None and found.season != release.season:
        return "saison"
    if complete and release.episodes and own.episodes and found.season is not None:
        if not found.episodes:
            return "episode"  # un pack de saison pour un seul épisode
    for field in ("resolution", "video_codec", "audio_codec", "hdr"):
        wanted, got = canonical(field, getattr(release, field)), getattr(found, field)
        if wanted and got and wanted != got and getattr(own, field) != got:
            return field
    if found.source == "HDCAM" and "HDCAM" not in (own.source, canonical("source", release.source)):
        return "source"
    if complete and release.year and found.year and found.year != release.year:
        if found.year != own.year and str(found.year) not in normalize_title(release.title).split():
            return "annee"
    if complete and release.group and found.group and not _is_tag(found.group):
        words = re.split(r"[\s._\-\[\]()+]+", name.lower())
        groups = {release.group.lower(), (own.group or "").lower()}
        if not groups & {found.group.lower(), *words}:
            return "groupe"
    if field_name := _language_contradiction(release, found.languages, own.languages):
        return field_name
    return "titre" if _other_title(release, name, found, titles) else ""


def _language_contradiction(release: Release, said: tuple[str, ...], own: tuple[str, ...]) -> str:
    have, found = set(release.languages), set(said) - set(own)
    france, quebec = {"VFF", "TRUEFRENCH", "VFI"}, {"VFQ"}
    for wanted, other in ((france, quebec), (quebec, france)):
        if have & wanted and not have & other and found & other and not set(said) & wanted:
            return "langue"
    audio = france | quebec | {"VF", "FRENCH", "MULTI"}
    if have & audio and "VOSTFR" in found and not set(said) & audio:
        return "langue"
    return ""
