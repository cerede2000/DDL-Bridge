"""Identité d'une édition, commune aux fournisseurs, au moteur, à la résolution
et à la remise RDT.

Deux fichiers différents ne doivent jamais partager une identité : tout ce qui
distingue une édition en fait partie. Les identifiants d'œuvre (IMDb, TMDB),
que le moteur complète après coup, n'en font pas partie.
"""

from __future__ import annotations

import hashlib
import re

from ddl_bridge.parsing.release import parse_release
from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.sdk.contracts import Release

_WRAPPERS = re.compile(r"(\.html?)$|(\.part\d+\.rar|\.r\d{2}|\.z\d{2}|\.7z\.\d{3})$", re.IGNORECASE)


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


def contradiction(release: Release, filename: str) -> str:
    """Champ par lequel un nom de fichier désigne une autre édition, sinon "".

    Un nom opaque ne dit rien : seule une valeur écrite et différente compte. Ce
    que le nom de la release dit lui-même n'est jamais une contradiction.
    """
    name = filename
    while (shorter := _WRAPPERS.sub("", name)) != name:
        name = shorter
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
    return _language_contradiction(release, found.languages, own.languages)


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
