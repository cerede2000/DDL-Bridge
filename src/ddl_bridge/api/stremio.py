"""Sortie Stremio (compatible AIOStreams) : ressource ``stream`` uniquement."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections import Counter
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from ddl_bridge import __version__
from ddl_bridge.parsing.release import parse_release
from ddl_bridge.parsing.traits import traits
from ddl_bridge.resolve.pipeline import part_number
from ddl_bridge.sdk import Candidate, MediaType, Release, ResolutionState, SearchQuery
from ddl_bridge.sdk.contracts import PLAYABLE_STATES
from ddl_bridge.search.engine import Group, Stored
from ddl_bridge.services import Services

log = logging.getLogger("ddl_bridge.stremio")
router = APIRouter()
ADDON_ID = "fr.cerede2000.ddlbridge"
MAX_GROUPS = 30
MAX_PER_GROUP = 3
_ID_RE = re.compile(r"^(tt\d{5,10})(?::(\d{1,3}):(\d{1,4}))?$")
_MEDIA_NAME = re.compile(r"\.(mkv|mp4|m4v|avi|webm|mov|ts|m3u8)$", re.IGNORECASE)
_WEB_READY = re.compile(r"\.mp4$", re.IGNORECASE)


def manifest_body() -> dict:
    return {
        "id": ADDON_ID,
        "version": __version__,
        "name": "DDL Bridge FR",
        "description": "Sources HTTP et HLS vérifiées, sans débrideur.",
        "resources": [{"name": "stream", "types": ["movie", "series"], "idPrefixes": ["tt"]}],
        "types": ["movie", "series"],
        "idPrefixes": ["tt"],
        "catalogs": [],
        "behaviorHints": {"configurable": False, "configurationRequired": False},
    }


@router.get("/{token}/manifest.json")
async def manifest(token: str, request: Request) -> Response:
    services: Services = request.app.state.services
    if services.profile_for_token(token) is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(manifest_body())


def _url_name(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1])


def _file_identity(release: Release, candidate: Candidate) -> str:
    """Ce qui désigne le même fichier d'une adresse temporaire à la suivante :
    son nom, sa partie et, pour une série, son épisode. Ni l'hôte ni le chemin."""
    name = candidate.filename or _url_name(candidate.url)
    marker = parse_release(name)
    if not candidate.filename and not _MEDIA_NAME.search(name):
        name = ""  # un chemin sans extension n'est qu'un jeton d'accès
    episode = (marker.season, marker.episodes) if release.type == MediaType.SERIES else None
    raw = json.dumps([name, part_number(candidate), episode])
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _names_another_episode(url: str, episode: tuple[int, int] | None) -> bool:
    """La destination annonce-t-elle un autre épisode que celui demandé ?"""
    if episode is None:
        return False
    found = parse_release(_url_name(url))
    season, number = episode
    return bool(found.episodes) and (
        found.season not in (None, season) or number not in found.episodes
    )


def _play_url(
    services: Services,
    item: Stored,
    candidate: Candidate,
    filename: str,
    access: tuple[str, str],
    episode: tuple[int, int] | None,
) -> str:
    expires = int(time.time()) + 6 * 3600
    token_ref, profile = access
    # Tout est signé : le jeton et le profil, dont la révocation et les filtres
    # sont réappliqués à la lecture, puis le fichier et l'épisode promis.
    key = services.resolver._key(candidate)
    identity = _file_identity(item.release, candidate)
    number = f"{episode[0]}x{episode[1]}" if episode else ""
    payload = f"{item.id}.{key}.{expires}.{token_ref}.{identity}.{number}.{profile}"
    opaque = urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    signature = services.signer.sign("play", payload)
    return f"{services.settings.public_url}/play/{opaque}.{signature}/{quote(filename, safe='')}"


def _reachable_by_player(services: Services, url: str) -> bool:
    """Un nom de service Docker n'est pas lisible depuis un téléviseur."""
    host = (urlsplit(url).hostname or "").lower()
    return services.settings.demo or "." in host or ":" in host or host == "localhost"


def _size_text(size: int | None) -> str:
    if not size:
        return "taille inconnue"
    if size < 1024**3:
        return f"{size / 1024**2:.0f} Mo" if size >= 1024**2 else "moins de 1 Mo"
    return f"{size / 1024**3:.2f} Go"


def _label(candidate: Candidate, resolution, release_name: str) -> str:
    """Nom sous lequel un fichier est proposé."""
    filename = candidate.filename or _url_name(resolution.url) or release_name
    if "." not in filename:
        filename += ".m3u8" if resolution.state == ResolutionState.PLAYABLE_HLS else ".mp4"
    return filename


async def _stream(
    services: Services,
    item: Stored,
    candidate: Candidate,
    resolution,
    mirror: int,
    access: tuple[str, str],
    episode: tuple[int, int] | None,
) -> dict | None:
    release = item.release
    hls = resolution.state == ResolutionState.PLAYABLE_HLS
    filename = _label(candidate, resolution, release.name)
    if resolution.needs_headers:
        if services.mediaflow is None:
            return None
        url = await services.mediaflow.encrypted_url(resolution.url, candidate.headers, hls=hls)
        if url is None:
            return None
    elif not _reachable_by_player(services, resolution.url):
        return None
    elif resolution.expires_at:
        url = _play_url(services, item, candidate, filename, access, episode)
    else:
        url = resolution.url
    details = [
        " ".join(release.languages) or "langue inconnue",
        _size_text(resolution.size or release.size),
        release.provider,
    ]
    found = traits(release)
    audio = " ".join(found.audio[:2])
    if found.atmos:
        audio = f"{audio} Atmos".strip()
    if audio and found.channels:
        audio = f"{audio} {found.channels}"
    technical = [
        p
        for p in (
            release.source,
            release.video_codec,
            audio,
            " ".join(found.hdr),
            " ".join(found.edition),
        )
        if p
    ]
    if found.subtitles:
        details.append("ST " + " ".join(found.subtitles))
    name = f"DDL Bridge\n{release.resolution or 'qualité ?'}"
    if mirror:
        name += f" · miroir {mirror + 1}"
    hints = {
        "filename": filename,
        "bingeGroup": "ddlbridge-"
        + "-".join([release.provider, release.resolution or "x", *release.languages, f"m{mirror}"]),
        "notWebReady": not (url.startswith("https://") and _WEB_READY.search(filename)),
    }
    if resolution.size or release.size:
        hints["videoSize"] = resolution.size or release.size
    return {
        "name": name,
        "description": "\n".join(
            [release.name, " · ".join(details)] + ([" ".join(technical)] if technical else [])
        ),
        "url": url,
        "behaviorHints": hints,
    }


def _matches_episode(candidate: Candidate, season: int | None, episode: int | None) -> bool:
    parsed = parse_release(candidate.filename or _url_name(candidate.url))
    return parsed.season == season and episode in parsed.episodes


async def group_streams(
    services: Services,
    group: Group,
    query: SearchQuery,
    access: tuple[str, str],
    excluded: Counter[str],
    verdicts: dict[str, Counter[str]],
) -> list[dict]:
    episode = None
    if query.season is not None and query.episode is not None:
        episode = (query.season, query.episode)
    result = await services.resolver.qualify(group.members, PLAYABLE_STATES)
    services.excluded.update(result.excluded)
    streams: list[dict] = []
    for package in result.packages:
        if len(package.candidates) != 1:  # une archive multipartie n'est pas lisible
            continue
        candidate, resolution = package.candidates[0], package.resolutions[0]
        release = package.member.release
        is_pack = release.type == MediaType.SERIES and not release.episodes
        if is_pack and not _matches_episode(candidate, query.season, query.episode):
            continue
        if _names_another_episode(resolution.url or "", episode):
            continue
        stream = await _stream(
            services, package.member, candidate, resolution, len(streams), access, episode
        )
        if stream:
            streams.append(stream)
        if len(streams) >= MAX_PER_GROUP:
            break
    excluded.update(result.excluded)
    for provider, counts in result.verdicts.items():
        verdicts.setdefault(provider, Counter()).update(counts)
    return streams


@router.get("/{token}/stream/{kind}/{content_id}.json")
async def stream(token: str, kind: str, content_id: str, request: Request) -> Response:
    services: Services = request.app.state.services
    profile = services.profile_for_token(token)
    if profile is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    match = _ID_RE.match(content_id)
    if kind not in ("movie", "series") or not match or (kind == "series") != bool(match.group(2)):
        return JSONResponse({"streams": []})
    media_type = MediaType(kind)
    media = await services.metadata.resolve(media_type, match.group(1), None)
    query = SearchQuery(
        media=media,
        media_type=media_type,
        season=int(match.group(2)) if match.group(2) else None,
        episode=int(match.group(3)) if match.group(3) else None,
    )
    result = await services.engine.search(profile, query)
    streams: list[dict] = []
    access = (services.tokens.reference(token), profile.id)
    started = time.monotonic()
    examined = 0
    excluded: Counter[str] = Counter()
    verdicts: dict[str, Counter[str]] = {}
    request_id = uuid4().hex
    status = "complete"
    rules = profile.for_type(media_type)
    per_resolution: Counter[str | None] = Counter()
    seen = 0  # groupes traités, vérifiés ou écartés faute de place
    members = [m for group in result.groups for m in group.members]
    with services.resolver.turn(services.settings.qualify_budget_seconds, members) as turn:
        for group in result.groups:
            if rules.max_results and len(streams) >= rules.max_results:
                break
            resolution = group.primary.release.resolution
            if rules.max_per_resolution and per_resolution[resolution] >= rules.max_per_resolution:
                seen += 1
                continue
            if examined >= MAX_GROUPS:
                status = "group_limit"
                break
            remaining_time = turn.deadline - time.monotonic()
            try:  # une réponse partielle vaut mieux qu'un lecteur qui abandonne
                found = await asyncio.wait_for(
                    group_streams(services, group, query, access, excluded, verdicts),
                    remaining_time,
                )
            except TimeoutError:
                services.resolver.expired(turn)
                status = "timeout"
                break
            if rules.max_per_resolution:
                found = found[: rules.max_per_resolution - per_resolution[resolution]]
            per_resolution[resolution] += len(found)
            streams += found
            examined += 1
            seen += 1
    if rules.max_results:
        streams = streams[: rules.max_results]
    services.last_qualification["stremio"] = {
        "status": status,
        "request_id": request_id,
        "media_type": media_type,
        "season": query.season,
        "episode": query.episode,
        "search_cached": result.cached,
        "search_partial": result.partial,
        "provider_reports": [r.public() for r in result.reports],
        "excluded_candidates": dict(excluded),
        "sources_stalled": sorted(turn.stalled | turn.skipped),
        "resolution_verdicts": {p: dict(c) for p, c in verdicts.items()},
        "groups_examined": examined,
        "groups_remaining": len(result.groups) - seen,
        "streams_returned": len(streams),
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
    return JSONResponse(
        {"streams": streams},
        headers={
            "Cache-Control": "no-store"
            if result.partial
            or status == "timeout"
            or excluded["source_lente"]
            or excluded["source_en_echec"]
            else "max-age=60",
            "X-DDL-Search-Partial": str(result.partial).lower(),
            "X-DDL-Search-Cached": str(result.cached).lower(),
            "X-DDL-Qualification-Status": status,
            "X-DDL-Request-ID": request_id,
        },
    )


@router.api_route("/play/{opaque}/{filename}", methods=["GET", "HEAD"])
async def play(opaque: str, filename: str, request: Request) -> Response:
    """Vérifie l'accès puis redirige. Aucun octet de média ne transite ici."""
    services: Services = request.app.state.services
    try:
        encoded, signature = opaque.rsplit(".", 1)
        payload = urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
        release_id, link_key, expires, token_ref, identity, number, profile_id = payload.split(
            ".", 6
        )
        season, _, wanted = number.partition("x")
        episode = (int(season), int(wanted)) if number else None
        valid = services.signer.verify(signature, "play", payload) and int(expires) > time.time()
    except (ValueError, UnicodeDecodeError):
        valid = False
    if not valid:
        return Response(status_code=404)
    item = services.engine.load(release_id)
    profile = services.profiles.get(profile_id)
    if item is None or profile is None or not services.engine.admits(profile, item):
        return Response(status_code=404)
    if not services.tokens.active(token_ref, profile_id):
        return Response(status_code=404)
    release = item.release
    is_pack = release.type == MediaType.SERIES and not release.episodes
    for fresh in (False, True):
        for candidate in await services.resolver.candidates(item, fresh=fresh):
            # Même adresse d'abord ; renouvelée, le fichier signé doit s'y retrouver.
            if services.resolver._key(candidate) != link_key and not fresh:
                continue
            if _file_identity(release, candidate) != identity:
                continue
            if is_pack and not (episode and _matches_episode(candidate, *episode)):
                continue
            resolution = await services.resolver.resolve(item, candidate)
            if (
                resolution.url
                and resolution.state in PLAYABLE_STATES
                and not resolution.needs_headers
                and not _names_another_episode(resolution.url, episode)
            ):
                return RedirectResponse(resolution.url, status_code=302)
    return Response(status_code=404)
