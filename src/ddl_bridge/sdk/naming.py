"""Fonctions communes de nommage, publiées aux plugins depuis le SDK 1.3.

Ce sont celles du noyau : un plugin n'a pas à en écrire d'autres. Rien n'est
inventé : ce qui n'est pas écrit reste inconnu.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ddl_bridge.parsing.release import (
    ParsedRelease,
    canonical_value,
    has_french_audio,
    metadata_languages,
    parse_episode,
    parse_release,
)
from ddl_bridge.parsing.text import dotted, normalize_title, parse_size, title_key
from ddl_bridge.sdk.contracts import MediaType, Release
from ddl_bridge.sdk.identity import canonical

__all__ = [
    "ParsedRelease",
    "canonical_value",
    "dotted",
    "has_french_audio",
    "metadata_languages",
    "normalize_title",
    "parse_episode",
    "parse_release",
    "parse_size",
    "release_from_name",
    "title_key",
]


def release_from_name(ref: str, name: str, **explicit: Any) -> Release:
    """Une ``Release`` à partir du nom publié et de ce que la source dit en plus.

    Les champs explicites non vides priment ; le reste est lu dans le nom.
    ``size`` accepte des octets ou « 4,2 Go » ; ``published_at`` un ``datetime``
    ou un texte ISO 8601. Une valeur illisible de ces deux champs devient
    inconnue. Un champ d'un type impossible lève ``pydantic.ValidationError``.
    """
    parsed = parse_release(name)
    values: dict[str, Any] = {
        "title": parsed.title or name,
        "year": parsed.year,
        "season": parsed.season,
        "episodes": parsed.episodes,
        "languages": parsed.languages,
        "resolution": parsed.resolution,
        "source": parsed.source,
        "video_codec": parsed.video_codec,
        "audio_codec": parsed.audio_codec,
        "hdr": parsed.hdr,
        "group": parsed.group,
    }
    values.update({k: v for k, v in explicit.items() if v not in (None, "", (), [])})
    for field in ("resolution", "source", "video_codec", "audio_codec", "hdr"):
        values[field] = canonical(field, values[field])
    if "type" not in values:
        values["type"] = MediaType.SERIES if values["season"] is not None else MediaType.MOVIE
    values["size"] = parse_size(values.get("size"))
    published = values.get("published_at")
    if isinstance(published, str):
        try:
            values["published_at"] = datetime.fromisoformat(published.replace("Z", "+00:00"))
        except ValueError:
            values["published_at"] = None
    return Release(ref=ref, name=name, **values)
