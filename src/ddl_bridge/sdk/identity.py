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


def contradiction(release: Release, filename: str) -> str:
    """Champ par lequel un nom de fichier désigne une autre édition, sinon "".

    Un nom opaque ne dit rien : seule une valeur écrite et différente compte.
    """
    name = filename
    while (shorter := _WRAPPERS.sub("", name)) != name:
        name = shorter
    found = parse_release(name)
    if found.episodes and (
        release.type == "movie"
        or (release.episodes and not set(found.episodes) <= set(release.episodes))
    ):
        return "episode"
    if found.season is not None and release.season is not None and found.season != release.season:
        return "saison"
    for field in ("resolution", "video_codec", "audio_codec"):
        wanted, got = getattr(release, field), getattr(found, field)
        if wanted and got and wanted != got:
            return field
    # Le groupe n'est lu que dans un nom de release complet, pas dans un titre d'URL.
    if found.resolution and release.group and found.group:
        if release.group.lower() != found.group.lower():
            return "groupe"
    france, quebec = {"VFF", "TRUEFRENCH", "VFI"}, {"VFQ"}
    for wanted, other in ((france, quebec), (quebec, france)):
        said = set(found.languages)
        have = set(release.languages)
        if have & wanted and not have & other and said & other and not said & wanted:
            return "langue"
    return ""
