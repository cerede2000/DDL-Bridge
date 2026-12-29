"""Classement configurable et déterministe.

Principe de ``core/ranking.py`` de Ranger (MIT) : une liste de critères appliqués
dans l'ordre, réécrite ici sur les releases du bridge. Sans préférence dans le
profil, l'ordre historique est conservé ; il départage toujours les égalités.
"""

from __future__ import annotations

from ddl_bridge.parsing.release import RESOLUTION_ORDER, SOURCE_ORDER
from ddl_bridge.parsing.traits import Traits, traits
from ddl_bridge.profiles import UNKNOWN, Profile
from ddl_bridge.sdk import Release

# Ordres appliqués quand un critère est demandé sans liste de préférence.
_DEFAULT_ORDERS: dict[str, tuple[str, ...]] = {
    "language": ("VFF", "TRUEFRENCH", "VFI", "VF", "FRENCH", "VFQ", "MULTI", "VOSTFR", "VO"),
    "resolution": ("2160p", "1080p", "720p", "480p"),
    "source": tuple(SOURCE_ORDER),
    "video_codec": ("x265", "AV1", "x264", "XviD"),
    "audio_codec": ("TrueHD", "DTS-X", "DTS-HD", "FLAC", "LPCM", "EAC3", "DTS", "AC3", "AAC"),
    "hdr": ("DV", "HDR10+", "HDR10", "HDR", "HLG", "SDR"),
}
_RESOLUTION_SCORE = {"2160p": 4000, "1080p": 3000, "720p": 2000, "480p": 1000}
_SOURCE_SCORE = {
    "REMUX": 500,
    "BluRay": 400,
    "WEB-DL": 350,
    "HDLight": 300,
    "BDRip": 280,
    "BRRip": 260,
    "WEBRip": 250,
    "HDRip": 180,
    "HDTV": 120,
    "DVDRip": 100,
    "TVRip": 80,
    "HDCAM": -2000,
}


def criteria(profile: Profile) -> tuple[str, ...]:
    """Ceux du profil ; à défaut, ceux dont il donne un ordre de préférence."""
    if profile.sort:
        return profile.sort
    declared = (
        ("language", profile.language_order),
        ("resolution", profile.resolution_order),
        ("source", profile.source_order),
        ("video_codec", profile.video_codec_order),
        ("audio_codec", profile.audio_codec_order),
        ("hdr", profile.hdr_order),
        ("provider", profile.provider_priority),
    )
    return tuple(name for name, order in declared if order)


def _values(criterion: str, found: Traits) -> tuple[str, ...]:
    single = {
        "resolution": found.resolution,
        "source": found.source,
        "video_codec": found.video_codec,
    }
    if criterion in single:
        value = single[criterion]
        return (value,) if value else ()
    return {"language": found.languages, "audio_codec": found.audio, "hdr": found.hdr}[criterion]


def _position(values: tuple[str, ...], order: tuple[str, ...]) -> int:
    """Rang de la meilleure valeur. Non listée : après la liste ; inconnue : en
    dernier, sauf si l'ordre place « unknown » ailleurs."""
    if not values:
        return order.index(UNKNOWN) if UNKNOWN in order else len(order) + 1
    return min(order.index(v) if v in order else len(order) for v in values)


def score(release: Release, profile: Profile) -> int:
    """Note de qualité d'ensemble ; plus haute, meilleure."""
    found = traits(release)
    total = _RESOLUTION_SCORE.get(found.resolution or "", 500)
    total += _SOURCE_SCORE.get(found.source or "", 150)
    total += 120 if "DV" in found.hdr else 0
    total += 80 if any(f.startswith("HDR") for f in found.hdr) else 0
    total += 30 if found.bit_depth and found.bit_depth >= 10 else 0
    total += {"x265": 40, "AV1": 50}.get(found.video_codec or "", 0)
    order = profile.language_order or _DEFAULT_ORDERS["language"]
    total += max(0, len(order) - _position(found.languages, order)) * 25
    if found.low_quality:
        total -= 2000
    return total


def _rank(criterion: str, profile: Profile, release: Release) -> int:
    if criterion == "size_desc":
        return -(release.size or 0)
    if criterion == "size_asc":
        return release.size or (1 << 62)  # taille inconnue en dernier
    if criterion == "score":
        return -score(release, profile)
    if criterion == "provider":
        order = profile.provider_priority
        return order.index(release.provider) if release.provider in order else len(order)
    order = getattr(profile, _ORDER_FIELDS[criterion]) or _DEFAULT_ORDERS[criterion]
    return _position(_values(criterion, traits(release)), order)


_ORDER_FIELDS = {
    "language": "language_order",
    "resolution": "resolution_order",
    "source": "source_order",
    "video_codec": "video_codec_order",
    "audio_codec": "audio_codec_order",
    "hdr": "hdr_order",
}


def preference(profile: Profile, release: Release) -> tuple[int, ...]:
    return tuple(_rank(criterion, profile, release) for criterion in criteria(profile))


def explain(profile: Profile, release: Release) -> list[dict]:
    """Pourquoi une release est classée là : critère, valeur lue et rang."""
    found = traits(release)
    lines = []
    for criterion in criteria(profile):
        if criterion.startswith("size"):
            value: object = release.size
        elif criterion == "score":
            value = score(release, profile)
        elif criterion == "provider":
            value = release.provider
        else:
            value = list(_values(criterion, found))
        lines.append(
            {"criterion": criterion, "value": value, "rank": _rank(criterion, profile, release)}
        )
    return lines


def default_order(release: Release) -> tuple:
    """L'ordre historique du bridge."""
    return (
        RESOLUTION_ORDER.get(release.resolution, 4),
        SOURCE_ORDER.get(release.source or "", 99),
        -(release.size or 0),
    )


def limit_groups(profile: Profile, groups: list) -> list:
    """Limites facultatives du profil, sur une liste déjà classée."""
    if profile.max_per_resolution:
        counts: dict[str | None, int] = {}
        kept = []
        for group in groups:
            resolution = group.primary.release.resolution
            counts[resolution] = counts.get(resolution, 0) + 1
            if counts[resolution] <= profile.max_per_resolution:
                kept.append(group)
        groups = kept
    return groups[: profile.max_results] if profile.max_results else groups
