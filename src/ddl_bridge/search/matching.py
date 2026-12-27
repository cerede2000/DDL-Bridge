"""Vérification des résultats : titre, année, identifiants, saison et épisode."""

from __future__ import annotations

from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.sdk import Release, SearchQuery


def reject_reason(release: Release, query: SearchQuery) -> str | None:
    """None si la release répond à la requête."""
    if query.media_type and release.type != query.media_type:
        return "type"
    media = query.media
    if media is not None:
        if media.imdb_id and release.imdb_id:
            if media.imdb_id != release.imdb_id:
                return "identifiant"
        elif media.tmdb_id and release.tmdb_id:
            if media.tmdb_id != release.tmdb_id:
                return "identifiant"
        else:
            titles = {normalize_title(t) for t in media.all_titles()}
            if normalize_title(release.title) not in titles:
                return "titre"
            movie = release.type == "movie"
            # Homonymes et remakes : un film sans année n'est pas confirmé.
            if media.year and release.year and media.year != release.year:
                return "annee"
            if movie and media.year and not release.year:
                return "annee_inconnue"
    elif query.text:
        wanted = f" {normalize_title(query.text)} "
        if wanted not in f" {normalize_title(release.title)} " and wanted not in (
            f" {normalize_title(release.name)} "
        ):
            return "titre"
    if query.season is not None:
        if release.season != query.season:
            return "saison"
        if query.episode is not None and release.episodes and query.episode not in release.episodes:
            return "episode"
    return None
