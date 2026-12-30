"""Sortie Stremio (compatible AIOStreams) : ressource ``stream`` uniquement."""

from __future__ import annotations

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
from urllib.parse import quote, urlsplit
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from ddl_bridge import __version__
from ddl_bridge.integrations.debrid_delivery import StreamError
from ddl_bridge.integrations.debrid_service import request_profile
from ddl_bridge.parsing.release import parse_release
from ddl_bridge.parsing.traits import traits
from ddl_bridge.profiles import Profile
from ddl_bridge.resolve import schedule
from ddl_bridge.resolve.pipeline import (
    DECLARED_TOLERANCE,
    Accept,
    Package,
    Qualification,
    one_file,
    part_number,
)
from ddl_bridge.resolve.stream_offer import (
    Offer,
    hoster_name,
    hoster_url,
    matches_episode,
    names_another_episode,
    offer,
    url_name,
)
from ddl_bridge.sdk import Candidate, MediaType, Release, Resolution, ResolutionState, SearchQuery
from ddl_bridge.sdk.contracts import PLAYABLE_STATES
from ddl_bridge.sdk.identity import substituted
from ddl_bridge.search.engine import Group, Stored
from ddl_bridge.services import Services

log = logging.getLogger("ddl_bridge.stremio")
router = APIRouter()
ADDON_ID = "fr.cerede2000.ddlbridge"
MAX_GROUPS = 30
MAX_PER_GROUP = 3
_ID_RE = re.compile(r"^(tt\d{5,10})(?::(\d{1,3}):(\d{1,4}))?$")
_MEDIA_NAME = re.compile(r"\.(mkv|mp4|m4v|avi|webm|mov|ts|m3u8)$", re.IGNORECASE)
# Types annoncés qui désignent un conteneur sans ambiguïté.
_CONTAINERS = {
    "video/mp4": ".mp4",
    "video/x-matroska": ".mkv",
    "video/webm": ".webm",
    "video/x-msvideo": ".avi",
    "video/mp2t": ".ts",
}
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


def _identity_name(candidate: Candidate) -> str:
    """Le nom qui distingue ce fichier, sinon ""."""
    if candidate.filename:
        return candidate.filename
    name = re.sub(r"\.html?$", "", url_name(candidate.url), flags=re.IGNORECASE)
    # Un chemin sans extension n'est qu'un jeton d'accès.
    return name if _MEDIA_NAME.search(name) else ""


def _file_identity(release: Release, candidate: Candidate) -> str:
    """Ce qui désigne le même fichier d'une adresse temporaire à la suivante :
    son nom, sa partie et, pour une série, son épisode. Ni l'hôte ni le chemin."""
    name = _identity_name(candidate)
    marker = parse_release(candidate.filename or url_name(candidate.url))
    episode = (marker.season, marker.episodes) if release.type == MediaType.SERIES else None
    raw = json.dumps([name, part_number(candidate), episode])
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _play_url(
    services: Services,
    item: Stored,
    candidate: Candidate,
    filename: str,
    access: tuple[str, str],
    episode: tuple[int, int] | None,
    size: int | None,
) -> str:
    expires = int(time.time()) + 6 * 3600
    token_ref, profile = access
    # Tout est signé : le jeton et le profil, dont la révocation et les filtres
    # sont réappliqués à la lecture, puis le fichier et l'épisode promis.
    key = services.resolver._key(candidate)
    identity = _file_identity(item.release, candidate)
    number = f"{episode[0]}x{episode[1]}" if episode else ""
    if size:  # la taille annoncée au lecteur est celle qu'il devra recevoir
        number += f"~{size}"
    payload = f"{item.id}.{key}.{expires}.{token_ref}.{identity}.{number}.{profile}"
    opaque = urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    signature = services.signer.sign("play", payload)
    return f"{services.settings.public_url}/play/{opaque}.{signature}/{quote(filename, safe='')}"


def _size_text(size: int | None) -> str:
    if not size:
        return "taille inconnue"
    if size < 1024**3:
        return f"{size / 1024**2:.0f} Mo" if size >= 1024**2 else "moins de 1 Mo"
    return f"{size / 1024**3:.2f} Go"


def _label(candidate: Candidate, resolution, release_name: str) -> str:
    """Nom sous lequel un fichier est proposé, sinon "". Un bout d'adresse sans
    extension de média peut être un jeton d'accès : le nom de la release le
    remplace. Le conteneur vient du nom ou du type annoncé, jamais d'une
    supposition."""
    named = url_name(resolution.url)
    filename = candidate.filename or (named if _MEDIA_NAME.search(named) else "")
    if _MEDIA_NAME.search(filename):
        return filename
    if resolution.state == ResolutionState.PLAYABLE_HLS:
        extension = ".m3u8"
    else:
        extension = _CONTAINERS.get((resolution.content_type or "").split(";")[0].strip(), "")
    return f"{filename or release_name}{extension}" if extension else ""


def _stream(
    services: Services,
    found: Offer,
    mirror: int,
    access: tuple[str, str],
    episode: tuple[int, int] | None,
) -> dict:
    item, candidate, resolution = found.package.member, found.candidate, found.resolution
    release = item.release
    if found.on_demand:
        filename = resolution.filename or hoster_name(candidate, resolution.url or "")
    else:
        filename = _label(candidate, resolution, release.name)
    size = resolution.size or candidate.size
    if not size and candidate.part is None and one_file(release):
        size = release.size
    # Rien n'est débloqué avant que le lecteur ouvre ce fichier.
    url = (
        _play_url(services, item, candidate, filename or "video", access, episode, size)
        if found.deferred
        else resolution.url or ""
    )
    details = [
        " ".join(release.languages) or "langue inconnue",
        _size_text(size),
        release.provider,
    ]
    tags = traits(release)
    audio = " ".join(tags.audio[:2])
    if tags.atmos:
        audio = f"{audio} Atmos".strip()
    if audio and tags.channels:
        audio = f"{audio} {tags.channels}"
    technical = [
        p
        for p in (
            release.source,
            release.video_codec,
            audio,
            " ".join(tags.hdr),
            " ".join(tags.edition),
        )
        if p
    ]
    if tags.subtitles:
        details.append("ST " + " ".join(tags.subtitles))
    name = f"DDL Bridge\n{release.resolution or 'qualité ?'}"
    if found.on_demand:
        name += " · AllDebrid"
        details.append("débloqué à la lecture")
    if mirror:
        name += f" · miroir {mirror + 1}"
    hints = {
        "bingeGroup": "ddlbridge-"
        + "-".join([release.provider, release.resolution or "x", *release.languages, f"m{mirror}"]),
        "notWebReady": bool(found.headers)
        or not (url.startswith("https://") and _WEB_READY.search(filename)),
    }
    if filename:  # inconnu : rien n'est annoncé
        hints["filename"] = filename
    if found.headers:
        # Forme prévue par le protocole Stremio : le lecteur les envoie lui-même.
        hints["proxyHeaders"] = {"request": found.headers}
    if size:
        hints["videoSize"] = size
    return {
        "name": name,
        "description": "\n".join(
            [release.name, " · ".join(details)] + ([" ".join(technical)] if technical else [])
        ),
        "url": url,
        "behaviorHints": hints,
    }


def _same_account(services: Services) -> bool:
    """Un lien virtuel vient du compte de préqualification : il n'est remis que si
    le Stream débloque avec ce même compte."""
    return (
        services.stream is not None
        and services.inspection is not None
        and services.stream.account.generation == services.inspection.generation
    )


def _offer(
    services: Services, package: Package, query: SearchQuery, profile: Profile
) -> Offer | str:
    return offer(
        package,
        season=query.season,
        episode=query.episode,
        debrid=services.stream is not None,
        virtual_allowed=_same_account(services),
        headers_allowed=profile.playback_headers,
        demo=services.settings.demo,
    )


def _offers(
    services: Services, result: Qualification, query: SearchQuery, profile: Profile
) -> list[Offer]:
    """Ce qu'un groupe vérifié peut proposer à un lecteur. Sans appel réseau."""
    answers = (_offer(services, package, query, profile) for package in result.packages)
    found = [answer for answer in answers if isinstance(answer, Offer)]
    # Ce qui se lit déjà passe devant ce qu'il faudra débloquer.
    found.sort(key=lambda entry: entry.on_demand)
    return found


def _accept_stream(services: Services) -> Accept | None:
    """Un lien d'hébergeur n'est proposé que si AllDebrid le prend maintenant."""
    stream = services.stream
    if stream is None:
        return None

    def accept(resolution: Resolution) -> tuple[str, bool]:
        if resolution.state != ResolutionState.HOSTER_LINK or not resolution.url:
            return "", False
        if resolution.via and not _same_account(services):
            return "stream_reference_d_un_autre_compte", False
        if reason := stream.eligible(hoster_url(resolution)):
            return f"stream_{reason}", reason != "hebergeur_non_pris_en_charge"
        return "", False

    return accept


def group_streams(
    services: Services,
    result: Qualification,
    query: SearchQuery,
    access: tuple[str, str],
    profile: Profile,
    wanted: int = MAX_PER_GROUP,
) -> list[dict]:
    episode = None
    if query.season is not None and query.episode is not None:
        episode = (query.season, query.episode)
    offers = _offers(services, result, query, profile)
    return [
        _stream(services, found, mirror, access, episode)
        for mirror, found in enumerate(offers[: min(wanted, MAX_PER_GROUP)])
    ]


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
    request_profile(profile, media_type)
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
            count = min(len(_offers(services, found, query, rules)), MAX_PER_GROUP)
            resolution = other.primary.release.resolution
            if rules.max_per_resolution:
                count = min(count, rules.max_per_resolution - per_resolution[resolution])
            per_resolution[resolution] += count
            total += count
        if rules.max_results and total >= rules.max_results:
            return False
        limit = rules.max_per_resolution
        return not limit or per_resolution[group.primary.release.resolution] < limit

    def unreadable(package: Package) -> str:
        """Pourquoi un fichier vérifié ne peut pas être remis à un lecteur : un
        groupe qui n'a que ceux-là ne prend pas la place d'un autre."""
        answer = _offer(services, package, query, rules)
        return "" if isinstance(answer, Offer) else answer

    walk = await schedule.walk(
        services.resolver,
        result.groups,
        states,
        budget=services.settings.qualify_budget_seconds,
        gate=room,
        cap=MAX_GROUPS,
        accept=_accept_stream(services),
        select=unreadable,
    )
    status = "group_limit" if walk.capped else "timeout" if walk.timed_out else "complete"
    shown: Counter[str | None] = Counter()
    examined = 0
    passing = False  # un fichier écarté pour une raison peut-être passagère
    kept = 0  # groupes utilisables retenus : la réponse en montre MAX_GROUPS au plus
    seen = 0  # groupes traités, vérifiés ou écartés faute de place
    for index, group in enumerate(result.groups):
        found = walk.result(index)
        services.excluded.update(found.excluded)
        excluded.update(found.excluded)
        passing |= found.transient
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
        added = group_streams(services, found, query, access, rules, wanted)
        shown[resolution] += len(added)
        streams += added
    if rules.max_results:
        streams = streams[: rules.max_results]
    # La recherche a pu durer : un jeton retiré entre-temps n'obtient rien.
    if not services.tokens.active(*access) or services.profiles.get(profile.id) is None:
        return JSONResponse({"error": "not found"}, status_code=404)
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
    # Une réponse vaut pour ce jeton seulement ; avec de quoi lire directement
    # une source (en-têtes, adresse à paramètres), elle n'est pas gardée.
    temporary = any(
        "proxyHeaders" in s["behaviorHints"] or urlsplit(s["url"]).query for s in streams
    )
    unsettled = result.partial or status == "timeout" or walk.unverified() or passing
    return JSONResponse(
        {"streams": streams},
        headers={
            "Cache-Control": "private, no-store"
            if temporary or unsettled
            else "private, max-age=60",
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
    # La source retrouvée ne peut pas être remise à un lecteur.
    "entetes_non_transmissibles": 409,
    "adresse_injoignable_par_le_lecteur": 409,
    "archive": 415,
    "autre_episode": 409,
    "source_indisponible": 404,
    "entetes_non_acceptes_par_le_profil": 409,
    "service_occupe": 503,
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
    episode: tuple[int, int] | None
    configuration: str  # empreinte de l'instance quand la demande est arrivée
    size: int | None = None  # taille annoncée à la recherche

    def another_size(self, size: int | None) -> bool:
        return substituted(self.size, size, DECLARED_TOLERANCE)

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
        if _configuration(services, item) != self.configuration:
            return False
        return services.engine.admits(profile, item, output="stream")


def _configuration(services: Services, item: Stored) -> str:
    """Secrets et réglages de la source de cette release ; "" si elle n'est plus."""
    instance = services.registry.instances.get(item.release.provider)
    return services.interactions.fingerprint(instance) if instance else ""


def _redirect(url: str) -> Response:
    """Le lecteur va chercher le fichier lui-même : aucun octet ne passe ici."""
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


async def _on_demand(
    play: _Play, candidate: Candidate, link: str, filename: str, hoster: str = ""
) -> Response:
    """Débloque le seul fichier demandé. Un HEAD ne débloque rien : le lecteur
    sonde souvent avant d'ouvrir, et chaque déblocage compte dans les quotas."""
    services = play.services
    stream = services.stream
    assert stream is not None
    # Un lien virtuel ne dit pas son hébergeur : il est donné à part.
    virtual = {"hoster": hoster} if hoster else {}
    await stream.ensure()
    found = stream.known(link)
    # Une adresse reprise a pu être révoquée depuis : un octet le dit.
    if found is not None and not play.head and await stream.revoked(found):
        stream.invalidate(link, found)
        found = None
    if found is None and play.head:
        media = "application/octet-stream"
        for kind, extension in _CONTAINERS.items():
            if filename.lower().endswith(extension):
                media = kind
        answer = Response(media_type=media)
        del answer.headers["content-length"]  # taille inconnue, et non nulle
        return answer
    if found is None:
        try:
            found = await stream.unlock(link, **virtual)
        except StreamError as exc:
            return _refused(exc.code, exc.retry_after)
    # Jamais un autre fichier à la place de celui qui a été choisi.
    other = await services.resolver.other_edition(play.item, found.filename)
    async with services.configuration.read():
        # Juste avant de remettre : le déblocage a pu durer.
        if not play.alive():
            return Response(status_code=404)
        if (
            other
            or names_another_episode(play.episode, url_name(found.url), found.filename)
            or play.another_size(found.size)
            or services.resolver.changed_file(play.item, candidate, found.size)
        ):
            stream.invalidate(link, found)
            return _refused("fichier_different")
    return _redirect(found.url)


@router.api_route("/play/{opaque}/{filename}", methods=["GET", "HEAD"])
async def play(opaque: str, filename: str, request: Request) -> Response:
    """Vérifie l'accès puis redirige vers la source. Chaque demande autorisée est
    comptée, sans adresse ni titre."""
    services: Services = request.app.state.services
    trace: dict[str, str] = {}
    async with services.configuration.read():
        outcome = await _play(services, opaque, request, trace)
    # Le déblocage, qui peut durer, se fait hors de la barrière.
    response = outcome if isinstance(outcome, Response) else await outcome()
    if not trace:
        return response  # accès refusé : rien n'est retenu
    ident = secrets.token_hex(4)
    refusal = response.headers.get("x-ddl-stream-error", "")
    if refusal:
        services.plays.refusals[refusal] += 1
        log.info("lecture %s source=%s : %s", ident, trace["source"], refusal)
    services.plays.add(
        id=ident,
        **trace,
        method=request.method,
        status=response.status_code,
        via="redirection" if response.status_code == 302 else "bridge",
        error=refusal,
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
        number, _, signed_size = number.partition("~")
        announced = int(signed_size) if signed_size else None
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
    request_profile(profile, release.type)
    session = hashlib.sha256(str(token_ref).encode()).hexdigest()[:8]
    trace.update(source=release.provider, session=session)
    is_pack = release.type == MediaType.SERIES and not release.episodes
    current = _Play(
        services,
        request,
        item,
        profile,
        token_ref,
        episode,
        _configuration(services, item),
        announced,
    )

    refusal = ""  # pourquoi le fichier retrouvé ne peut pas être lu
    found_again = False
    for fresh in (False, True):
        same = [
            candidate
            for candidate in await services.resolver.candidates(item, fresh=fresh)
            if _file_identity(release, candidate) == identity
            and not (is_pack and not (episode and matches_episode(candidate, *episode)))
        ]
        for candidate in same:
            # Même adresse d'abord ; renouvelée, le fichier signé doit s'y retrouver.
            renewed = services.resolver._key(candidate) != link_key
            if renewed and not fresh:
                continue
            # Sans nom, rien ne le distingue d'un autre : il doit être le seul.
            unnamed = renewed and not _identity_name(candidate)
            if unnamed and len(same) > 1:
                continue
            found_again = True
            resolution = await services.resolver.resolve(item, candidate)
            # La résolution a pu durer : accès relu avant toute remise.
            if not current.alive():
                return Response(status_code=404)
            if resolution.state == ResolutionState.INTERACTION_REQUIRED:
                refusal = "interaction_requise"
                continue
            hosted = resolution.state == ResolutionState.HOSTER_LINK
            if hosted and services.stream is None:
                refusal = "stream_desactive"
                continue
            if not resolution.url or not (hosted or resolution.state in PLAYABLE_STATES):
                continue
            # Un lien d'hébergeur sans nom ne se reconnaît qu'à son adresse.
            if hosted and unnamed:
                continue
            # Un fichier sans nom doit en plus peser ce qui a été annoncé ; une
            # liste HLS n'a pas de taille, être la seule suffit alors.
            unproven = (
                unnamed
                and resolution.state != ResolutionState.PLAYABLE_HLS
                and not (current.size and resolution.size)
            )
            if current.another_size(resolution.size) or unproven:
                refusal = "fichier_different"
                continue
            answer = offer(
                Package(item, release.name, [candidate], [resolution]),
                season=episode[0] if episode else None,
                episode=episode[1] if episode else None,
                debrid=services.stream is not None,
                virtual_allowed=_same_account(services),
                headers_allowed=profile.for_type(release.type).playback_headers,
                demo=services.settings.demo,
            )
            if not isinstance(answer, Offer):
                refusal = answer
            elif answer.on_demand:
                return partial(
                    _on_demand,
                    current,
                    candidate,
                    resolution.url,
                    resolution.filename or hoster_name(candidate, resolution.url),
                    hoster_url(resolution) if resolution.via else "",
                )
            elif answer.headers:
                # Une redirection ne garantit pas que des en-têtes suivent.
                refusal = "entetes_non_transmissibles"
            else:
                return _redirect(resolution.url)
    if not refusal and found_again:
        refusal = "source_indisponible"
    return _refused(refusal) if refusal else Response(status_code=404)
