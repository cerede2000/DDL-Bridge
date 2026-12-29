"""Ce qu'on sait d'une release pour la filtrer, la classer et l'afficher.

Les champs déclarés par la source priment ; le reste est lu dans le nom. Une
information absente reste absente : rien n'est supposé.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from ddl_bridge.parsing.release import ParsedRelease, parse_release
from ddl_bridge.sdk.contracts import Release


@dataclass(frozen=True)
class Traits:
    resolution: str | None
    source: str | None
    video_codec: str | None
    hdr: tuple[str, ...]
    audio: tuple[str, ...]  # tous les formats annoncés
    atmos: bool
    channels: str | None
    bit_depth: int | None
    languages: tuple[str, ...]  # telles qu'annoncées, plus les variantes VFF/VFQ
    subtitles: tuple[str, ...]
    low_quality: str | None
    edition: tuple[str, ...]


@lru_cache(maxsize=4096)
def _parsed(name: str) -> ParsedRelease:
    return parse_release(name)


def _variants(languages: tuple[str, ...], name: str) -> tuple[str, ...]:
    """« TRUEFRENCH » est une VFF ; « VF2 » annonce la VFF et la VFQ."""
    found = list(languages)
    if "TRUEFRENCH" in found:
        found.append("VFF")
    if "VF" in found and "vf2" in name.lower():
        found += ["VF2", "VFF", "VFQ"]
    return tuple(dict.fromkeys(found))


def _merge(first: tuple[str, ...], second: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*first, *second)))


def traits(release: Release) -> Traits:
    parsed = _parsed(release.name)
    hdr = release.hdr_formats or parsed.hdr_formats
    if release.hdr:
        hdr = _merge((release.hdr,), hdr)
    # « HDR » seul n'ajoute rien à côté d'un format précis.
    if "HDR" in hdr and any(f in hdr for f in ("HDR10", "HDR10+")):
        hdr = tuple(f for f in hdr if f != "HDR")
    audio = release.audio_formats or parsed.audio_formats
    if release.audio_codec:
        audio = _merge((release.audio_codec,), audio)
    return Traits(
        resolution=release.resolution,
        source=release.source,
        video_codec=release.video_codec,
        hdr=hdr,
        audio=audio,
        atmos=parsed.atmos or "Atmos" in release.audio_formats,
        channels=release.audio_channels or parsed.audio_channels,
        bit_depth=parsed.bit_depth,
        languages=_variants(release.languages, release.name),
        subtitles=release.subtitles or parsed.subtitles,
        low_quality=parsed.low_quality or ("CAM" if release.source == "HDCAM" else None),
        edition=parsed.edition,
    )
