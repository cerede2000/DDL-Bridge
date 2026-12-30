"""Recherche de diagnostic : le même moteur, ses raisons en plus.

Rien n'est publié (ni index, ni flux des nouveautés, ni cache persistant),
rien n'est téléchargé, aucun NZB n'est émis, aucune remise n'est créée et aucun
lien n'est renvoyé.
"""

from __future__ import annotations

import asyncio
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ddl_bridge.admin import views
from ddl_bridge.api.newznab import arr_title, build_query, quota_for
from ddl_bridge.integrations.debrid_service import request_profile
from ddl_bridge.parsing.traits import traits
from ddl_bridge.profiles import Profile
from ddl_bridge.resolve import schedule
from ddl_bridge.resolve.pipeline import Qualification
from ddl_bridge.sdk import Media, MediaType, ResolutionState, SearchQuery
from ddl_bridge.search.engine import Stored
from ddl_bridge.search.ranking import criteria, explain
from ddl_bridge.services import Services, accept_download

MAX_GROUPS = 100
MAX_REJECTED = 100
_USABLE = frozenset(
    {ResolutionState.HOSTER_LINK, ResolutionState.PLAYABLE_HTTP, ResolutionState.PLAYABLE_HLS}
)


class DiagnosticRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["general", "movie", "series", "season", "episode"] = "general"
    query: str = Field(default="", max_length=200)
    year: int | None = Field(default=None, ge=1870, le=2200)
    imdb: str = Field(default="", pattern=r"^(tt)?[0-9]{0,9}$")
    tmdb: int | None = Field(default=None, ge=1, le=999_999_999)
    season: int | None = Field(default=None, ge=0, le=999)
    episode: int | None = Field(default=None, ge=0, le=9999)
    profile: str = Field(default="", max_length=80)
    providers: tuple[str, ...] = Field(default=(), max_length=50)
    refresh: bool = False
    qualify: int = Field(default=0, ge=0, le=10)


async def _query(services: Services, wanted: DiagnosticRequest) -> SearchQuery:
    """Comme le ferait Sonarr ou Radarr pour les mêmes critères."""
    if wanted.kind == "season" and wanted.season is None:
        raise ValueError("saison attendue")
    if wanted.kind == "episode" and (wanted.season is None or wanted.episode is None):
        raise ValueError("saison et épisode attendus")
    params = {
        "q": wanted.query.strip(),
        "imdbid": wanted.imdb,
        "tmdbid": str(wanted.tmdb or ""),
    }
    mode = {"general": "search", "movie": "movie"}.get(wanted.kind, "tvsearch")
    if wanted.kind in ("season", "episode"):
        params["season"] = str(wanted.season)
    if wanted.kind == "episode":
        params["ep"] = str(wanted.episode)
    if mode == "movie" and wanted.year and params["q"]:
        params["q"] = f"{params['q']} {wanted.year}"
    query = await build_query(services, mode, params)
    if query is None:
        raise ValueError("aucun critère")
    if mode == "tvsearch" and wanted.year and query.text:
        media = Media(type=MediaType.SERIES, title=query.text, year=wanted.year)
        query = query.model_copy(update={"media": media, "text": None})
    return query


def _describe(item: Stored) -> dict:
    release = item.release
    found = traits(release)
    return {
        "id": item.id,
        "name": release.name,
        "provider": release.provider,
        "type": release.type,
        "year": release.year,
        "season": release.season,
        "episodes": list(release.episodes),
        "size_bytes": release.size,
        "resolution": release.resolution,
        "source": release.source,
        "video_codec": release.video_codec,
        "audio": [*found.audio, *(["Atmos"] if found.atmos else [])],
        "audio_channels": found.channels,
        "hdr": list(found.hdr),
        "languages": list(found.languages),
        "subtitles": list(found.subtitles),
        "edition": list(found.edition),
        "low_quality": found.low_quality,
    }


def _criteria(profile: Profile) -> dict:
    """Ce qui diffère d'un profil vide, et l'ordre de classement appliqué."""
    declared = profile.model_dump(mode="json", exclude_defaults=True, exclude={"id"})
    return {"profile": profile.id, "declared": declared, "ranking": list(criteria(profile))}


def _verdict(result: Qualification, outcome: str) -> dict:
    if outcome == "open" and not result.failed and not result.excluded["source_en_echec"]:
        return {"status": "delai_depasse"}
    return {
        "status": "utilisable" if result.usable else "inutilisable",
        "packages": len(result.packages),
        "excluded": dict(result.excluded),
        "verdicts": {p: dict(c) for p, c in result.verdicts.items()},
    }


def _titles(media: Media | None, wanted: set[str]) -> dict | None:
    """Les titres connus de l'œuvre et leur origine, pour les langues utilisées."""
    if media is None:
        return None
    return {
        "canonical": media.title,
        "original": media.original_title,
        "english": media.english_title,
        "localized": {tag: media.localized_title(tag) for tag in sorted(wanted)},
        "aliases": list(media.titles),
        "provenance": media.provenance or "requete",
        "imdb": media.imdb_id,
        "tmdb": media.tmdb_id,
        "year": media.year,
    }


async def diagnose(services: Services, wanted: DiagnosticRequest) -> dict:
    name = wanted.profile or services.arr_profile.id
    base = services.profiles.get(name)
    if base is None:
        raise ValueError("profil inconnu")
    started = time.monotonic()
    query = await _query(services, wanted)
    # Le diagnostic respecte le renoncement du profil diagnostiqué.
    request_profile(base, query.media_type)
    engine = services.engine
    profile = base.for_type(query.media_type)
    instances = engine.instances_for(base, query.media_type)
    if wanted.providers:
        unknown = set(wanted.providers) - set(services.registry.instances)
        if unknown:
            raise ValueError("fournisseur inconnu")
        instances = [i for i in services.registry.enabled() if i.id in wanted.providers]
    results = await asyncio.gather(
        *(
            engine.provider_results(i, query, refresh=wanted.refresh, publish=False)
            for i in instances
        )
    )
    kept: list[Stored] = []
    rejected: list[dict] = []
    rejected_total = 0
    for result in results:
        allowed = engine.apply_profile(base, result, record=False)
        kept += allowed
        accepted = {item.id for item in allowed}
        for item in result.items:
            if item.id in accepted:
                continue
            rules = base.for_type(item.release.type)
            reasons = rules.rejections(item.release)
            if item.superseded:
                reasons.append("substitue")
            if rules.providers and item.release.provider not in rules.providers:
                reasons.append("fournisseur")
            rejected_total += 1
            if len(rejected) < MAX_REJECTED:
                rejected.append({**_describe(item), "reasons": reasons})
    ranked = engine._finalize(kept, profile)
    # Comme pour Sonarr et Radarr : une version vérifiée puis jugée inutilisable
    # ne prend pas de place.
    quota = quota_for(base, query)
    groups: list[dict] = []
    over_limit = 0
    # Les premières versions sont vérifiées comme pour une recherche réelle,
    # sans que rien n'en reste : ni verdict, ni pause, ni page.
    checked = ranked[: wanted.qualify]
    walk = await schedule.walk(
        services.resolver.observer(),
        checked,
        _USABLE,
        budget=services.settings.qualify_budget_seconds,
        accept=accept_download(services.known_download_policy()),
    )
    verdicts = {}
    for index, group in enumerate(checked):
        found = walk.result(index)
        verdicts[group.primary.id] = _verdict(found, walk.outcome(index, found))
    for group in ranked:
        if quota.full(group):
            over_limit += 1
            continue
        if len(groups) >= MAX_GROUPS:
            quota.take(group)
            continue
        primary = group.primary
        entry = {
            **_describe(primary),
            "published": engine.load(primary.id) is not None,
            "position": len(groups) + 1,
            "title": arr_title(primary),
            "mirrors": [m.release.provider for m in group.alternates],
            "ranking": explain(profile, primary.release),
        }
        if primary.id in verdicts:
            entry["qualification"] = verdicts[primary.id]
        if entry.get("qualification", {}).get("status") != "inutilisable":
            quota.take(group)
        groups.append(entry)
    return {
        "query": query.model_dump(mode="json", exclude_none=True),
        "criteria": _criteria(profile),
        "languages": views.languages(services),
        "titles": _titles(query.media, {i.search_language for i in instances}),
        "providers": [r.report.public() for r in results],
        "groups": groups,
        "groups_total": len(ranked),
        "qualification": walk.report(),
        "groups_over_limit": over_limit,
        "rejected": rejected,
        "rejected_total": rejected_total,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
