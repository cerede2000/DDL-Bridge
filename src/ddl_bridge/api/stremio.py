"""Sortie Stremio (compatible AIOStreams) : ressource ``stream`` uniquement."""

from __future__ import annotations

import logging
import re
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from urllib.parse import quote, unquote, urlsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from ddl_bridge import __version__
from ddl_bridge.parsing.release import parse_release
from ddl_bridge.sdk import Candidate, MediaType, ResolutionState, SearchQuery
from ddl_bridge.sdk.contracts import PLAYABLE_STATES
from ddl_bridge.search.engine import Group, Stored
from ddl_bridge.services import Services

log = logging.getLogger("ddl_bridge.stremio")
router = APIRouter()
ADDON_ID = "fr.cerede2000.ddlbridge"
MAX_GROUPS = 30
MAX_PER_GROUP = 3
_ID_RE = re.compile(r"^(tt\d{5,10})(?::(\d{1,3}):(\d{1,4}))?$")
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


def _play_url(
    services: Services, item: Stored, candidate: Candidate, filename: str, profile: str
) -> str:
    expires = int(time.time()) + 6 * 3600
    # Le profil voyage avec le lien : ses filtres sont réappliqués à la lecture.
    payload = f"{item.id}.{services.resolver._key(candidate)}.{expires}.{profile}"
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


async def _stream(
    services: Services,
    item: Stored,
    candidate: Candidate,
    resolution,
    mirror: int,
    profile: str,
) -> dict | None:
    release = item.release
    hls = resolution.state == ResolutionState.PLAYABLE_HLS
    path_name = unquote(urlsplit(resolution.url).path.rsplit("/", 1)[-1])
    filename = candidate.filename or path_name or release.name
    if "." not in filename:
        filename += ".m3u8" if hls else ".mp4"
    if resolution.needs_headers:
        if services.mediaflow is None:
            return None
        url = await services.mediaflow.encrypted_url(resolution.url, candidate.headers, hls=hls)
        if url is None:
            return None
    elif not _reachable_by_player(services, resolution.url):
        return None
    elif resolution.expires_at:
        url = _play_url(services, item, candidate, filename, profile)
    else:
        url = resolution.url
    details = [
        " ".join(release.languages) or "langue inconnue",
        _size_text(resolution.size or release.size),
        release.provider,
    ]
    technical = [
        p for p in (release.source, release.video_codec, release.audio_codec, release.hdr) if p
    ]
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
    parsed = parse_release(candidate.filename or urlsplit(candidate.url).path.rsplit("/", 1)[-1])
    return parsed.season == season and episode in parsed.episodes


async def group_streams(
    services: Services, group: Group, query: SearchQuery, profile: str
) -> list[dict]:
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
        stream = await _stream(
            services, package.member, candidate, resolution, len(streams), profile
        )
        if stream:
            streams.append(stream)
        if len(streams) >= MAX_PER_GROUP:
            break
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
    for group in result.groups[:MAX_GROUPS]:
        streams += await group_streams(services, group, query, profile.id)
    return JSONResponse({"streams": streams}, headers={"Cache-Control": "max-age=60"})


@router.api_route("/play/{opaque}/{filename}", methods=["GET", "HEAD"])
async def play(opaque: str, filename: str, request: Request) -> Response:
    """Vérifie l'accès puis redirige. Aucun octet de média ne transite ici."""
    services: Services = request.app.state.services
    try:
        encoded, signature = opaque.rsplit(".", 1)
        payload = urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
        release_id, link_key, expires, profile_id = payload.split(".", 3)
        valid = services.signer.verify(signature, "play", payload) and int(expires) > time.time()
    except (ValueError, UnicodeDecodeError):
        valid = False
    if not valid:
        return Response(status_code=404)
    item = services.engine.load(release_id)
    profile = services.profiles.get(profile_id)
    if item is None or profile is None or not services.engine.admits(profile, item):
        return Response(status_code=404)
    for fresh in (False, True):
        for candidate in await services.resolver.candidates(item, fresh=fresh):
            if services.resolver._key(candidate) != link_key and not fresh:
                continue
            if fresh and candidate.filename != unquote(filename):
                continue  # URL renouvelée : même fichier exigé
            resolution = await services.resolver.resolve(item, candidate)
            if (
                resolution.url
                and resolution.state in PLAYABLE_STATES
                and not resolution.needs_headers
            ):
                return RedirectResponse(resolution.url, status_code=302)
    return Response(status_code=404)
