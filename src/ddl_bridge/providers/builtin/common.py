"""Construction d'une ``Release`` à partir d'un nom et de champs explicites."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ddl_bridge.parsing.release import parse_release
from ddl_bridge.parsing.text import parse_size
from ddl_bridge.sdk import MediaType, Release
from ddl_bridge.sdk.identity import canonical


def release_from_name(ref: str, name: str, **explicit: Any) -> Release:
    """Les champs explicites priment ; le reste est lu dans le nom, sans invention."""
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
