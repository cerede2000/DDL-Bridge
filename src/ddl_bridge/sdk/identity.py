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
# Des crochets sans adresse font partie du titre (« [REC] »).
_DOMAIN = r"(?:com|net|org|to|ws|cc|info|lol|site|xyz|biz|vip|cam|pro|zone|club|online|fr|tv)"
_SITE_PREFIX = re.compile(
    rf"^\s*(?:[\[{{][^\]}}]*(?:www\.|\.{_DOMAIN}\b)[^\]}}]*[\]}}]|www\.[\w-]+\.[a-z]{{2,6}}|"
    rf"[\w-]+\.{_DOMAIN}(?=[\s._]+-))[\s._-]*",
    re.IGNORECASE,
)
_IMDB_IN_NAME = re.compile(r"(?<![a-z0-9])tt(\d{7,8})(?![a-z0-9])", re.IGNORECASE)
_TMDB_IN_NAME = re.compile(r"tmdb(?:id)?[\s._\-=:]*(\d{1,8})(?![a-z0-9])", re.IGNORECASE)
# Mots qui ne changent pas l'œuvre désignée.
_FILLER = frozenset(
    (
        *("the", "a", "an", "le", "la", "les", "l", "un", "une"),
        *("of", "de", "du", "des", "and", "et"),
        *("volume", "vol", "part", "partie", "chapitre", "chapter", "episode", "saga"),
        *("extended", "unrated", "uncut", "remastered", "proper", "repack", "internal"),
        *("imax", "complete", "integrale", "edition", "directors", "director", "cut"),
        *("final", "version", "longue", "custom", "limited", "theatrical", "ultimate"),
        *("special", "collector", "anniversary", "restored", "hybrid"),
        *("telecharger", "regarder", "voir", "streaming", "gratuit", "torrent", "ddl"),
    )
)
_GENERIC = frozenset(
    (
        *("video", "movie", "film", "download", "sample", "stream"),
        *("playlist", "master", "index", "file", "media", "output"),
    )
)
_STUDIOS = frozenset(("marvel", "marvels", "disney", "disneys", "dc"))
_COUNTRIES = frozenset(("us", "uk", "fr", "au", "ca", "nz"))
_POSSESSIVE = re.compile(r"['’]s(?![^\W_])", re.IGNORECASE)
_NUMBERS = {
    **{
        numeral: str(value)
        for value, numeral in enumerate(("ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"), 2)
    },
    **dict.fromkeys(("one", "first", "premier", "premiere", "1er", "1ere"), "1"),
    **dict.fromkeys(("two", "second", "seconde", "deuxieme", "2eme"), "2"),
    **dict.fromkeys(("three", "third", "troisieme", "3eme"), "3"),
}
_SEASON_RANGE = re.compile(
    r"(?<![a-z0-9])s(\d{1,2})[\s._]*(?:-|à|a|to)[\s._]*s(\d{1,2})(?![a-z0-9])", re.IGNORECASE
)
# Mots d'un nom de fichier qui ne sont pas un titre.
_NOT_A_TITLE = _GENERIC | {"embed", "hls", "original", "disc", "disque"}
_NUMBERING = re.compile(r"(?:e|ep|cd|dvd|s)?\d{1,4}")
# Signature de site ou d'équipe entre crochets, ou premier mot d'un titre (« [REC] »).
_LEADING_BRACKET = re.compile(r"^\s*[\[{][^\]}]*[\]}][\s._-]*")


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


def substituted(
    reference: int | None, current: int | None, tolerance: float = SIZE_TOLERANCE
) -> bool:
    """Deux tailles connues trop différentes : ce n'est plus le même fichier."""
    if not reference or not current:
        return False
    return abs(reference - current) > tolerance * max(reference, current)


def _plain(title: str) -> list[str]:
    return normalize_title(_POSSESSIVE.sub("s", title)).split()  # « Howl's » = « Howls »


def _title_words(title: str) -> list[str]:
    words = [_NUMBERS.get(w, w) for w in _plain(title)]
    if len(words) > 1 and words[0] in _STUDIOS:
        words = words[1:]
    return [w for w in words if w not in _FILLER] or words


def _series_words(words: list[str]) -> list[str]:
    """Sans l'année ni le pays ajoutés à la fin d'un titre de série."""
    while len(words) > 1 and (words[-1] in _COUNTRIES or re.fullmatch(r"(19|20)\d\d", words[-1])):
        words = words[:-1]
    return words


def _within(short: list[str], long: list[str]) -> bool:
    remaining = iter(long)
    return all(word in remaining for word in short)


def _same_title(name: str, known: str, *, series: bool, same_year: bool) -> bool:
    if "".join(_plain(name)) == "".join(_plain(known)):  # « XMen », « LArnacoeur »
        return True
    first, second = _title_words(name), _title_words(known)
    if "".join(first) == "".join(second):  # « Spider-Man » et « Spiderman »
        return True
    if series:  # un titre d'épisode vient après SxxEyy : rien ne s'ajoute avant
        return _series_words(first) == _series_words(second)
    short, long = sorted((first, second), key=len)
    if not short:
        return False
    if long[: len(short)] == short:  # sous-titre ajouté ou omis, pas une suite
        extra = long[len(short) :]
        if set(extra) == {"1"}:  # « Dune » et « Dune : première partie »
            return True
        return same_year and not any(w.isdigit() and w != "1" for w in extra)
    # Numéro de saga intercalé : « Harry Potter 4 et la Coupe de feu ».
    if [w for w in long if not w.isdigit()] == short and not long[-1].isdigit():
        return True
    # Mot omis au milieu : « Astérix (et Obélix) Mission Cléopâtre ».
    ends = (short[0], short[-1]) == (long[0], long[-1])
    return same_year and len(short) > 1 and ends and _within(short, long)


def _clues(found) -> int:
    """Ce qu'un nom affirme : zéro pour un nom opaque."""
    return sum(
        map(
            bool,
            (
                found.year,
                found.resolution,
                found.source,
                found.video_codec,
                found.audio_codec,
                found.languages,
                found.season is not None,
            ),
        )
    )


def _known_title(release: Release, found, titles: Iterable[str]) -> bool:
    own = parse_release(release.name).title
    known = [release.title, own, *release.aliases, *titles]
    same_year = bool(found.year) and found.year == release.year
    series = release.type == "series"
    return any(_same_title(found.title, t, series=series, same_year=same_year) for t in known if t)


def _other_title(release: Release, found, titles: Iterable[str]) -> bool:
    """Le nom est un nom de release qui désigne clairement une autre œuvre."""
    if not _clues(found):
        return False
    words = _title_words(found.title)
    noise = all(w in _NOT_A_TITLE or _NUMBERING.fullmatch(w) for w in words)
    if noise and not set(words) & set(_title_words(release.title)):
        return False  # « Episode 02 », « CD1 », « hls » : aucun titre annoncé
    if len(words) == 1 and len(words[0]) >= 8 and re.search(r"\d.*[a-z]|[a-z].*\d", words[0]):
        return False  # empreinte ou identifiant d'hébergeur
    return not _known_title(release, found, titles)


def _compatible_hdr(wanted: str, got: str, name: str) -> bool:
    """« HDR » seul couvre HDR10 et HDR10+, et un DV qui écrit aussi HDR."""
    if "HDR" in (wanted, got) and wanted.startswith("HDR") and got.startswith("HDR"):
        return True
    return wanted.startswith("HDR") and got == "DV" and "hdr" in name.lower()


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
    if _plain(parse_release(name).title) == _plain(parse_release(release.name).title):
        if normalize_title(re.sub(r"\.\w{2,4}$", "", name)) == normalize_title(release.name):
            return ""  # le nom même de la release
    while (shorter := _SITE_PREFIX.sub("", name)) != name and shorter:
        name = shorter
    if field_name := _other_work(release, name):
        return field_name
    found, own = parse_release(name), parse_release(release.name)
    complete = bool(found.resolution)  # un nom de release, pas un titre d'URL
    seasons = None if release.episodes else _SEASON_RANGE.search(release.name)
    covered = seasons is not None and found.season in range(int(seasons[1]), int(seasons[2]) + 1)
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
        if not covered:
            return "saison"
    if complete and release.episodes and own.episodes and found.season is not None:
        if not found.episodes:
            return "episode"  # un pack de saison pour un seul épisode
    for field in ("resolution", "video_codec", "audio_codec", "hdr"):
        wanted, got = canonical(field, getattr(release, field)), getattr(found, field)
        if wanted and got and wanted != got and getattr(own, field) != got:
            if not (field == "hdr" and _compatible_hdr(wanted, got, name)):
                return field
    if found.source == "HDCAM" and "HDCAM" not in (own.source, canonical("source", release.source)):
        return "source"
    if release.year and found.year and found.year not in (release.year, own.year):
        # Seule, l'année ne compte que si le reste du nom désigne bien cette œuvre.
        if str(found.year) not in normalize_title(release.title).split():
            if _clues(found) > 1 or _known_title(release, found, titles):
                return "annee"
    if complete and release.group and found.group and not _is_tag(found.group):
        words = re.split(r"[\s._\-\[\]()+]+", name.lower())
        groups = {release.group.lower(), (own.group or "").lower()}
        if not groups & {found.group.lower(), *words}:
            return "groupe"
    if field_name := _language_contradiction(release, found.languages, own.languages):
        return field_name
    if not _other_title(release, found, titles):
        return ""
    bare = _LEADING_BRACKET.sub("", name)
    if bare and bare != name and not _other_title(release, parse_release(bare), titles):
        return ""
    return "titre"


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
