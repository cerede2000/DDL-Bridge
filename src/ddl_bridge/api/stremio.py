"""Sortie Stremio (compatible AIOStreams) : ressource ``stream`` uniquement."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from ddl_bridge import __version__
from ddl_bridge.integrations.debrid_service import request_profile
from ddl_bridge.parsing.release import parse_release
from ddl_bridge.parsing.traits import traits
from ddl_bridge.profiles import Profile
from ddl_bridge.resolve import schedule
from ddl_bridge.resolve.pipeline import Accept, Package, Qualification, part_number
from ddl_bridge.sdk import Candidate, MediaType, Release, Resolution, ResolutionState, SearchQuery
from ddl_bridge.sdk.contracts import PLAYABLE_STATES
from ddl_bridge.search.engine import Group, Stored
from ddl_bridge.services import Services
from ddl_bridge.stream.cache import Renew, Source
from ddl_bridge.stream.serve import serve as serve_cached
from ddl_bridge.stream.unlock import (
    ARCHIVE_NAME,
    MEDIA_NAME,
    StreamError,
    Unlocked,
    probe_source,
)

log = logging.getLogger("ddl_bridge.stremio")
router = APIRouter()
ADDON_ID = "fr.cerede2000.ddlbridge"
MAX_GROUPS = 30
MAX_PER_GROUP = 3
_ID_RE = re.compile(r"^(tt\d{5,10})(?::(\d{1,3}):(\d{1,4}))?$")
_MEDIA_NAME = re.compile(r"\.(mkv|mp4|m4v|avi|webm|mov|ts|m3u8)$", re.IGNORECASE)
_WEB_READY = re.compile(r"\.mp4$", re.IGNORECASE)


def manifest_body(on_demand: bool = False) -> dict:
    description = "Sources HTTP et HLS vérifiées, sans débrideur."
    if on_demand:
        description = "Sources HTTP et HLS vérifiées ; hébergeurs via AllDebrid à la demande."
    return {
        "id": ADDON_ID,
        "version": __version__,
        "name": "DDL Bridge FR",
        "description": description,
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
    return JSONResponse(manifest_body(services.stream is not None))


def _url_name(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1])


def _identity_name(candidate: Candidate) -> str:
    """Le nom qui distingue ce fichier, sinon ""."""
    if candidate.filename:
        return candidate.filename
    name = re.sub(r"\.html?$", "", _url_name(candidate.url), flags=re.IGNORECASE)
    # Un chemin sans extension n'est qu'un jeton d'accès.
    return name if _MEDIA_NAME.search(name) else ""


def _file_identity(release: Release, candidate: Candidate) -> str:
    """Ce qui désigne le même fichier d'une adresse temporaire à la suivante :
    son nom, sa partie et, pour une série, son épisode. Ni l'hôte ni le chemin."""
    name = _identity_name(candidate)
    marker = parse_release(candidate.filename or _url_name(candidate.url))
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


def _through_cache(services: Services, resolution: Resolution) -> bool:
    """Lecture servie par le bridge : un fichier progressif, sans en-têtes. HLS
    garde son parcours, et MediaFlow n'est pas doublé d'un second cache."""
    return (
        services.cache is not None
        and resolution.state == ResolutionState.PLAYABLE_HTTP
        and not resolution.needs_headers
    )


def _reachable_by_player(services: Services, url: str) -> bool:
    """Un nom de service Docker n'est pas lisible depuis un téléviseur."""
    host = (urlsplit(url).hostname or "").lower()
    return services.settings.demo or "." in host or ":" in host or host == "localhost"


def _hoster_name(candidate: Candidate, url: str, release_name: str) -> str:
    """Nom du fichier derrière un lien d'hébergeur : annoncé, lu dans l'adresse
    (souvent « film.mkv.html »), sinon celui de la release."""
    name = candidate.filename or _url_name(url)
    name = re.sub(r"\.html?$", "", name, flags=re.IGNORECASE)
    if MEDIA_NAME.search(name) or ARCHIVE_NAME.search(name):
        return name
    return f"{release_name}.mkv"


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
    on_demand = resolution.state == ResolutionState.HOSTER_LINK
    if on_demand:
        filename = resolution.filename or _hoster_name(
            candidate, resolution.url or "", release.name
        )
    else:
        filename = _label(candidate, resolution, release.name)
    url: str | None
    # Rien n'est débloqué avant que le lecteur ouvre ce fichier.
    if on_demand or _through_cache(services, resolution):
        url = _play_url(services, item, candidate, filename, access, episode)
    elif resolution.needs_headers:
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
    if on_demand:
        name += " · AllDebrid"
        details.append("débloqué à la lecture")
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


def _playable(
    services: Services, result: Qualification, query: SearchQuery
) -> list[tuple[Package, Candidate, Resolution]]:
    """Ce qu'un groupe vérifié peut proposer à un lecteur, sans appel réseau."""
    episode = None
    if query.season is not None and query.episode is not None:
        episode = (query.season, query.episode)
    found = []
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
        if resolution.state == ResolutionState.HOSTER_LINK:
            name = resolution.filename or _hoster_name(
                candidate, resolution.url or "", release.name
            )
            if services.stream is None or ARCHIVE_NAME.search(name):
                continue
        elif resolution.needs_headers:
            if services.mediaflow is None:
                continue
        elif not _through_cache(services, resolution) and not _reachable_by_player(
            services, resolution.url or ""
        ):
            continue
        found.append((package, candidate, resolution))
    # Ce qui se lit déjà passe devant ce qu'il faudra débloquer.
    found.sort(key=lambda entry: entry[2].state == ResolutionState.HOSTER_LINK)
    return found


def _accept_stream(services: Services) -> Accept | None:
    """Un lien d'hébergeur n'est proposé que si AllDebrid le prend maintenant."""
    stream = services.stream
    if stream is None:
        return None

    def accept(resolution: Resolution) -> tuple[str, bool]:
        if resolution.state != ResolutionState.HOSTER_LINK or not resolution.url:
            return "", False
        if reason := stream.eligible(_hoster_url(resolution)):
            return f"stream_{reason}", reason != "hebergeur_non_pris_en_charge"
        return "", False

    return accept


def _hoster_url(resolution: Resolution) -> str:
    """Ce qui dit l'hébergeur : pour un lien virtuel, son hébergeur réel."""
    return f"https://{resolution.host}/" if resolution.via else resolution.url or ""


async def group_streams(
    services: Services,
    result: Qualification,
    query: SearchQuery,
    access: tuple[str, str],
    wanted: int = MAX_PER_GROUP,
) -> list[dict]:
    episode = None
    if query.season is not None and query.episode is not None:
        episode = (query.season, query.episode)
    streams: list[dict] = []
    for package, candidate, resolution in _playable(services, result, query):
        if len(streams) >= min(wanted, MAX_PER_GROUP):
            break
        stream = await _stream(
            services, package.member, candidate, resolution, len(streams), access, episode
        )
        if stream:
            streams.append(stream)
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
    request_profile(profile.for_type(media_type).debrid_inspection)
    states = PLAYABLE_STATES
    if services.stream is not None:
        await services.stream.ensure()
        states = PLAYABLE_STATES | {ResolutionState.HOSTER_LINK}
    result = await services.engine.search(profile, query, output="stream")
    streams: list[dict] = []
    access = (services.tokens.reference(token), profile.id)
    started = time.monotonic()
    excluded: Counter[str] = Counter()
    verdicts: dict[str, Counter[str]] = {}
    request_id = uuid4().hex
    rules = profile.for_type(media_type)

    def room(above: list[tuple[Group, Qualification]], group: Group) -> bool:
        """Les limites du profil comptent les flux que donneront les groupes
        utilisables classés devant."""
        if len(above) >= MAX_GROUPS:
            return False
        total, per_resolution = 0, Counter[str | None]()
        for other, found in above:
            count = min(len(_playable(services, found, query)), MAX_PER_GROUP)
            resolution = other.primary.release.resolution
            if rules.max_per_resolution:
                count = min(count, rules.max_per_resolution - per_resolution[resolution])
            per_resolution[resolution] += count
            total += count
        if rules.max_results and total >= rules.max_results:
            return False
        limit = rules.max_per_resolution
        return not limit or per_resolution[group.primary.release.resolution] < limit

    walk = await schedule.walk(
        services.resolver,
        result.groups,
        states,
        budget=services.settings.qualify_budget_seconds,
        gate=room,
        cap=MAX_GROUPS,
        accept=_accept_stream(services),
    )
    status = "group_limit" if walk.capped else "timeout" if walk.timed_out else "complete"
    shown: Counter[str | None] = Counter()
    examined = 0
    kept = 0  # groupes utilisables retenus : la réponse en montre MAX_GROUPS au plus
    seen = 0  # groupes traités, vérifiés ou écartés faute de place
    # MediaFlow est le seul appel restant : borné, sans entamer la vérification.
    try:
        async with asyncio.timeout(services.settings.qualify_budget_seconds):
            for index, group in enumerate(result.groups):
                found = walk.result(index)
                services.excluded.update(found.excluded)
                excluded.update(found.excluded)
                for provider, counts in found.verdicts.items():
                    verdicts.setdefault(provider, Counter()).update(counts)
                outcome = walk.outcome(index, found)
                # Une version morte ne prend pas la place d'une version utilisable.
                if outcome == "usable":
                    if kept >= MAX_GROUPS:
                        status = "group_limit"
                        break
                    kept += 1
                decided = outcome != "open"
                examined += decided
                resolution = group.primary.release.resolution
                full = rules.max_results and len(streams) >= rules.max_results
                if rules.max_per_resolution:
                    full = full or shown[resolution] >= rules.max_per_resolution
                seen += bool(decided or full)
                if full:
                    continue
                wanted = MAX_PER_GROUP
                if rules.max_per_resolution:
                    wanted = rules.max_per_resolution - shown[resolution]
                added = await group_streams(services, found, query, access, wanted)
                shown[resolution] += len(added)
                streams += added
    except TimeoutError:
        status = "timeout"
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
        "sources_stalled": walk.left_behind(),
        "qualification": walk.report(),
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
            if result.partial or status == "timeout" or walk.unverified()
            else "max-age=60",
            "X-DDL-Search-Partial": str(result.partial).lower(),
            "X-DDL-Search-Cached": str(result.cached).lower(),
            "X-DDL-Qualification-Status": status,
            "X-DDL-Request-ID": request_id,
        },
    )


# Diagnostic de déblocage → statut HTTP. Le code est aussi rendu en en-tête.
_STREAM_STATUS = {
    "preparation_en_cours": 503,
    "preparation_echouee": 502,
    "fichier_introuvable": 404,
    "lien_protege": 403,
    "format_illisible": 415,
    "reponse_html": 502,
    "erreur_reseau": 502,
    "lien_refuse": 502,
    "taille_incoherente": 502,
    "fichier_different": 409,
    "destination_refusee": 502,
    "interaction_requise": 403,
}


def _refused(code: str, retry_after: float | None = None) -> Response:
    headers = {"X-DDL-Stream-Error": code, "Cache-Control": "no-store"}
    if retry_after is not None:
        headers["Retry-After"] = str(max(1, int(retry_after)))
    return Response(status_code=_STREAM_STATUS.get(code, 503), headers=headers)


@dataclass
class _Play:
    """La demande de lecture, une fois l'accès vérifié."""

    services: Services
    request: Request
    item: Stored
    profile: Profile
    token_ref: str
    identity: str  # fichier choisi, pour le cache
    episode: tuple[int, int] | None

    @property
    def head(self) -> bool:
        return self.request.method == "HEAD"

    def alive(self) -> bool:
        """Relu à chaque fois : jeton, profil et release ont pu être retirés."""
        services = self.services
        if not services.tokens.active(self.token_ref, self.profile.id):
            return False
        profile = services.profiles.get(self.profile.id)
        item = services.engine.load(self.item.id)
        if profile is None or item is None:
            return False
        return services.engine.admits(profile, item, output="stream")

    async def serve(self, source: Source, renew: Renew, content_type: str) -> Response:
        assert self.services.cache is not None
        found = await self.services.cache.open(self.identity, source, renew)
        return await serve_cached(
            self.services.cache,
            found,
            self.services.player,
            head=self.head,
            range_header=self.request.headers.get("range"),
            if_range=self.request.headers.get("if-range"),
            content_type=content_type or "video/x-matroska",
            alive=self.alive,
        )


def _bypass(url: str) -> Response:
    """La source n'honore pas les plages : la lire à travers le cache obligerait
    à tout télécharger. Le lecteur y va directement."""
    return RedirectResponse(url, status_code=302, headers={"X-DDL-Stream-Cache": "bypass"})


async def _on_demand(play: _Play, link: str, filename: str, hoster: str = "") -> Response:
    """Débloque le seul fichier demandé. Un HEAD ne débloque rien : le lecteur
    sonde souvent avant d'ouvrir, et chaque déblocage compte dans les quotas."""
    services = play.services
    stream = services.stream
    assert stream is not None
    # Un lien virtuel ne dit pas son hébergeur : il est donné à part.
    virtual = {"hoster": hoster} if hoster else {}
    await stream.ensure()
    found = stream.known(link)
    if found is None and play.head:
        media = "video/mp4" if _WEB_READY.search(filename) else "video/x-matroska"
        answer = Response(media_type=media, headers={"Accept-Ranges": "bytes"})
        del answer.headers["content-length"]  # taille inconnue, et non nulle
        return answer
    if found is None:
        try:
            found = await stream.unlock(link, **virtual)
        except StreamError as exc:
            return _refused(exc.code, exc.retry_after)
    async with services.configuration.read():
        if not play.alive():  # le déblocage a pu durer
            return Response(status_code=404)
    # Jamais un autre fichier à la place de celui qui a été choisi.
    if (
        await services.resolver.other_edition(play.item, found.filename)
        or _names_another_episode(found.url, play.episode)
        or _names_another_episode(found.filename, play.episode)
    ):
        stream.invalidate(link)
        return _refused("fichier_different")
    if services.cache is None or "mpegurl" in found.content_type:
        return RedirectResponse(found.url, status_code=302)
    if not found.ranges or not found.size:
        return _bypass(found.url)

    def source(unlocked: Unlocked) -> Source:
        return Source(
            unlocked.url,
            unlocked.size or 0,
            stream.http,
            unlocked.validator,
            unlocked.content_type,
        )

    async def renew() -> Source:
        stream.invalidate(link)
        return source(await stream.unlock(link, **virtual))

    return await play.serve(source(found), renew, found.content_type)


async def _direct(play: _Play, candidate: Candidate, url: str) -> Response:
    """Source HTTP progressive lue à travers le cache."""
    services = play.services
    instance = services.registry.get(play.item.release.provider)
    if instance is None:
        return Response(status_code=404)
    http = services.resolver._probe_client(instance)

    async def source(address: str) -> Source | None:
        found = await probe_source(http, address)
        if found.status != 206 or not found.ranges or not found.size:
            return None
        return Source(address, found.size, http, found.validator, found.content_type)

    async def renew() -> Source:
        for other in await services.resolver.candidates(play.item, fresh=True):
            if _identity_name(other) != _identity_name(candidate):
                continue
            resolution = await services.resolver.resolve(play.item, other, fresh=True)
            if resolution.url and resolution.state == ResolutionState.PLAYABLE_HTTP:
                if found := await source(resolution.url):
                    return found
        raise StreamError("lien_expire")

    try:
        first = await source(url)
    except StreamError as exc:
        return _refused(exc.code, exc.retry_after)
    if first is None:
        return _bypass(url)
    return await play.serve(first, renew, first.content_type)


@router.api_route("/play/{opaque}/{filename}", methods=["GET", "HEAD"])
async def play(opaque: str, filename: str, request: Request) -> Response:
    """Vérifie l'accès puis redirige, ou sert le fichier depuis le cache s'il est
    activé. Chaque demande autorisée est comptée, sans adresse ni titre."""
    services: Services = request.app.state.services
    trace: dict[str, str] = {}
    async with services.configuration.read():
        outcome = await _play(services, opaque, request, trace)
    # Déblocage et sondes, qui peuvent durer, se font hors de la barrière.
    response = outcome if isinstance(outcome, Response) else await outcome()
    if not trace:
        return response  # accès refusé : rien n'est retenu
    ident = secrets.token_hex(4)
    refusal = response.headers.get("x-ddl-stream-error", "")
    if refusal:
        services.player.refusals[refusal] += 1
        log.info("lecture %s source=%s : %s", ident, trace["source"], refusal)
    services.player.recent.append(
        {
            "id": ident,
            "at": int(time.time()),
            **trace,
            "method": request.method,
            "status": response.status_code,
            "via": "cache"
            if response.headers.get("x-ddl-stream-cache") == "on"
            else "redirection"
            if response.status_code == 302
            else "bridge",
            "error": refusal,
        }
    )
    response.headers["X-DDL-Stream-Request"] = ident
    return response


async def _play(
    services: Services, opaque: str, request: Request, trace: dict[str, str]
) -> Response | Callable[[], Awaitable[Response]]:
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
    if (
        item is None
        or profile is None
        or not services.engine.admits(profile, item, output="stream")
    ):
        return Response(status_code=404)
    if not services.tokens.active(token_ref, profile_id):
        return Response(status_code=404)
    release = item.release
    request_profile(profile.for_type(release.type).debrid_inspection)
    session = hashlib.sha256(str(token_ref).encode()).hexdigest()[:8]
    trace.update(source=release.provider, session=session)
    is_pack = release.type == MediaType.SERIES and not release.episodes

    def play_request(candidate: Candidate, identity: str, link_key: str) -> _Play:
        # Un fichier sans nom ne se distingue que par son adresse d'origine.
        cached_as = f"{item.id}:{identity}"
        if not _identity_name(candidate):
            cached_as += f":{link_key}"
        return _Play(services, request, item, profile, token_ref, cached_as, episode)

    refusal = ""  # pourquoi le fichier retrouvé ne peut pas être lu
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
            if resolution.state == ResolutionState.INTERACTION_REQUIRED:
                refusal = "interaction_requise"
            elif resolution.state == ResolutionState.HOSTER_LINK and services.stream is None:
                refusal = "stream_desactive"
            if (
                services.stream is not None
                and resolution.url
                and resolution.state == ResolutionState.HOSTER_LINK
                # Un lien sans nom de fichier ne se reconnaît qu'à son adresse.
                and (_identity_name(candidate) or services.resolver._key(candidate) == link_key)
                and not _names_another_episode(resolution.url, episode)
            ):
                return partial(
                    _on_demand,
                    play_request(candidate, identity, link_key),
                    resolution.url,
                    resolution.filename or _hoster_name(candidate, resolution.url, release.name),
                    _hoster_url(resolution) if resolution.via else "",
                )
            if (
                resolution.url
                and resolution.state in PLAYABLE_STATES
                and not resolution.needs_headers
                and not _names_another_episode(resolution.url, episode)
            ):
                if _through_cache(services, resolution):
                    current = play_request(candidate, identity, link_key)
                    return partial(_direct, current, candidate, resolution.url)
                return RedirectResponse(resolution.url, status_code=302)
    return _refused(refusal) if refusal else Response(status_code=404)
