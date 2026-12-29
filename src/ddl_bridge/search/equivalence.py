"""Equivalent editions are separate releases: only pre-publication selection."""

from __future__ import annotations

from ddl_bridge.parsing.traits import traits
from ddl_bridge.sdk import MediaType, Release, substituted


def equivalent(a: Release, b: Release) -> bool:
    # Strong shared ID and no conflicting ID; never use title fuzzy matching.
    if not (
        (a.imdb_from_source and b.imdb_from_source and a.imdb_id and a.imdb_id == b.imdb_id)
        or (a.tmdb_from_source and b.tmdb_from_source and a.tmdb_id and a.tmdb_id == b.tmdb_id)
    ):
        return False
    if any(x and y and x != y for x, y in ((a.imdb_id, b.imdb_id), (a.tmdb_id, b.tmdb_id))):
        return False
    if (
        a.type != b.type
        or not a.year
        or a.year != b.year
        or a.season != b.season
        or a.episodes != b.episodes
    ):
        return False
    # A pack without an explicit complete scope cannot be proven equivalent.
    if a.type == MediaType.SERIES and (a.season is None or not a.episodes):
        return False
    if not a.size or not b.size or min(a.size, b.size) <= 0 or substituted(a.size, b.size):
        return False
    ta, tb = traits(a), traits(b)
    if not all(
        (
            ta.resolution,
            ta.source,
            ta.video_codec,
            ta.audio,
            ta.hdr,
            ta.languages,
            ta.subtitles,
            tb.resolution,
            tb.source,
            tb.video_codec,
            tb.audio,
            tb.hdr,
            tb.languages,
            tb.subtitles,
        )
    ):
        return False
    # MULTI/VOSTFR alone do not prove which audio languages exist.
    if not (set(ta.languages) - {"MULTI", "VOSTFR"} and set(tb.languages) - {"MULTI", "VOSTFR"}):
        return False
    if ta.low_quality or tb.low_quality:
        return False
    return (
        ta.resolution == tb.resolution
        and ta.source == tb.source
        and ta.video_codec == tb.video_codec
        and set(ta.audio) == set(tb.audio)
        and set(ta.hdr) == set(tb.hdr)
        and ta.atmos == tb.atmos
        and set(ta.languages) == set(tb.languages)
        and set(ta.subtitles) == set(tb.subtitles)
        and ta.edition == tb.edition
        and ta.channels == tb.channels
        and ta.bit_depth == tb.bit_depth
    )
