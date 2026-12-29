"""Sortie Generic Newznab (pour Prowlarr) et NZB de liaison (pour RDT)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import Counter
from datetime import UTC, datetime
from email.utils import format_datetime
from urllib.parse import urlencode
from uuid import uuid4
from xml.etree import ElementTree as ET

from fastapi import APIRouter, Request, Response

from ddl_bridge import __version__
from ddl_bridge.metadata.resolver import normalize_imdb
from ddl_bridge.parsing.release import parse_episode, parse_release
from ddl_bridge.parsing.text import dotted
from ddl_bridge.parsing.traits import traits
from ddl_bridge.profiles import Profile
from ddl_bridge.sdk import Media, MediaType, ResolutionState, SearchQuery
from ddl_bridge.search.engine import Group, Stored
from ddl_bridge.search.ranking import Quota
from ddl_bridge.security import same_secret
from ddl_bridge.services import Services

log = logging.getLogger("ddl_bridge.newznab")
router = APIRouter()

NEWZNAB_NS = "http://www.newznab.com/DTD/2010/feeds/attributes/"
NZB_NS = "http://www.newzbin.com/DTD/2003/nzb"
ET.register_namespace("newznab", NEWZNAB_NS)
MAX_LIMIT = 100
DEFAULT_LIMIT = 50
CATEGORIES = {
    2000: ("Movies", {2030: "SD", 2040: "HD", 2045: "UHD"}),
    5000: ("TV", {5030: "SD", 5040: "HD", 5045: "UHD"}),
}
_LANGUAGE_NAMES = {"MULTI": "MULTi"}
_FRENCH = ("VFF", "VFQ", "VFI", "VF", "TRUEFRENCH", "FRENCH")


def _xml(element: ET.Element, media_type: str = "application/xml", status: int = 200) -> Response:
    body = ET.tostring(element, encoding="utf-8", xml_declaration=True)
    return Response(body, status_code=status, media_type=f"{media_type}; charset=utf-8")


def error(code: int, description: str, status: int = 200) -> Response:
    return _xml(ET.Element("error", code=str(code), description=description), status=status)


def categories_for(stored: Stored) -> list[int]:
    release = stored.release
    parent = 2000 if release.type == MediaType.MOVIE else 5000
    offset = None
    if release.resolution == "2160p":
        offset = 45
    elif release.resolution in ("1080p", "720p"):
        offset = 40
    elif release.resolution == "480p" or release.source in ("DVDRip", "TVRip"):
        offset = 30
    return [parent] if offset is None else [parent, parent + offset]


def arr_title(stored: Stored) -> str:
    """Nom analysable par Sonarr/Radarr, sans inventer d'information."""
    r = stored.release
    parts = [dotted(stored.media_title or r.title) or dotted(r.name)]
    if r.type == MediaType.MOVIE:
        if r.year:
            parts.append(str(r.year))
    elif r.season is not None:
        parts.append(f"S{r.season:02d}" + "".join(f"E{e:02d}" for e in r.episodes))
    tags = []
    if "MULTI" in r.languages:
        tags.append("MULTi")
    french = [t for t in _FRENCH if t in r.languages]
    if french:
        tags.append("FRENCH" if french[0] == "VF" else french[0])
    if "VOSTFR" in r.languages:
        tags.append("VOSTFR")
    if "VO" in r.languages and not french:
        tags.append("VO")
    parts += tags
    found = traits(r)
    # Plusieurs HDR ou l'Atmos sont repris pour les Custom Formats des Arr.
    hdr = ".".join(found.hdr) if len(found.hdr) > 1 else r.hdr
    audio = r.audio_codec
    if found.atmos:
        audio = f"{audio}.Atmos" if audio else "Atmos"
    parts += [p for p in (r.resolution, r.source, r.video_codec, hdr, audio) if p]
    name = ".".join(parts)
    return f"{name}-{r.group}" if r.group else name


def nzb_url(services: Services, release_id: str, profile: str) -> str:
    ttl = services.settings.nzb_link_ttl_seconds
    expires = (int(time.time()) // 86400) * 86400 + ttl  # stable sur la journée
    signature = services.signer.sign("nzb", release_id, profile, expires)
    query = urlencode({"profile": profile, "exp": expires, "sig": signature})
    return f"{services.settings.internal_url}/nzb/{release_id}.nzb?{query}"


def caps(services: Services) -> Response:
    tmdb = ",tmdbid" if services.settings.tmdb_api_key else ""
    root = ET.Element("caps")
    ET.SubElement(root, "server", version=__version__, title="DDL Bridge FR")
    ET.SubElement(root, "limits", max=str(MAX_LIMIT), default=str(DEFAULT_LIMIT))
    searching = ET.SubElement(root, "searching")
    for name, params in (
        ("search", "q"),
        ("movie-search", f"q,imdbid{tmdb}"),
        ("tv-search", f"q,season,ep,imdbid{tmdb}"),
    ):
        ET.SubElement(searching, name, available="yes", supportedParams=params)
    for name in ("audio-search", "music-search", "book-search"):
        ET.SubElement(searching, name, available="no")
    categories = ET.SubElement(root, "categories")
    for ident, (label, subs) in CATEGORIES.items():
        category = ET.SubElement(categories, "category", id=str(ident), name=label)
        for sub, sub_label in subs.items():
            ET.SubElement(category, "subcat", id=str(sub), name=sub_label)
    return _xml(root)


def _digits(value: str | None, pattern: str) -> int | None:
    """None si absent ; ValueError (« Incorrect parameter ») si mal formé."""
    text = (value or "").strip()
    if not text:
        return None
    match = re.fullmatch(pattern, text)
    if not match:
        raise ValueError("paramètre numérique invalide")
    return int(match.group(1))


def _imdb_id(value: str | None) -> str | None:
    if not (value or "").strip():
        return None
    identifier = normalize_imdb(value)
    if identifier is None:
        raise ValueError("identifiant IMDb invalide")
    return identifier


def _tmdb_id(value: str | None) -> int | None:
    identifier = _digits(value, r"([0-9]{1,9})")
    if identifier == 0:
        raise ValueError("identifiant TMDB invalide")
    return identifier


def _season(value: str | None) -> int | None:
    return _digits(value, r"[Ss]?([0-9]{1,4})")


def _episode(value: str | None) -> int | None:
    return _digits(value, r"[Ee]?([0-9]{1,4})")


async def build_query(services: Services, mode: str, params) -> SearchQuery | None:
    """None : flux des nouveautés (aucun critère)."""
    text = (params.get("q") or "").strip()[:200] or None
    imdb = _imdb_id(params.get("imdbid"))
    tmdb = _tmdb_id(params.get("tmdbid"))
    season = _season(params.get("season"))
    episode = _episode(params.get("ep"))
    media_type = {"movie": MediaType.MOVIE, "tvsearch": MediaType.SERIES}.get(mode)
    if media_type is None:
        wanted = _wanted_categories(params.get("cat"))
        if wanted and all(c < 3000 for c in wanted):
            media_type = MediaType.MOVIE
        elif wanted and all(c >= 5000 for c in wanted):
            media_type = MediaType.SERIES
    if not (text or imdb or tmdb or season is not None or episode is not None):
        return None
    year = None
    if text:
        if media_type == MediaType.SERIES or season is not None or episode is not None:
            # Un titre de série n'est pas un nom de release. Ne pas supprimer
            # ses années, langues ou mots techniques éventuellement légitimes.
            parsed_season, parsed_episodes, position = parse_episode(text)
            if position is not None and position > 0:
                if season is not None and season != parsed_season:
                    raise ValueError("saison contradictoire")
                season = parsed_season
                if episode is not None and parsed_episodes and episode not in parsed_episodes:
                    raise ValueError("episode contradictoire")
                if episode is None and len(parsed_episodes) == 1:
                    episode = parsed_episodes[0]
                text = text[:position].rstrip(" ._-([") or text
        else:
            parsed = parse_release(text)
            if parsed.season is not None and season is None:
                season = parsed.season
                episode = parsed.episodes[0] if parsed.episodes and episode is None else episode
            year = parsed.year
            text = parsed.title or text
    if episode is not None and season is None:
        raise ValueError("episode sans saison")
    if season is not None:
        if media_type == MediaType.MOVIE:
            raise ValueError("saison pour un film")
        media_type = MediaType.SERIES
    media = None
    if imdb or tmdb:
        media = await services.metadata.resolve(media_type or MediaType.MOVIE, imdb, tmdb)
        if text:
            media = media.model_copy(update={"titles": (*media.titles, text)})
        text = None
    elif text and year and media_type == MediaType.MOVIE:
        media = Media(type=media_type, title=text, year=year)
        text = None
    return SearchQuery(
        media=media, media_type=media_type, text=text, season=season, episode=episode
    )


def _wanted_categories(value: str | None) -> list[int]:
    return [int(c) for c in (value or "").split(",") if c.strip().isdigit()]


def _matches_category(stored: Stored, wanted: list[int]) -> bool:
    return not wanted or bool(set(categories_for(stored)) & set(wanted))


async def usable_groups(
    services: Services, groups: list[Group], offset: int, limit: int, pages: str, quota: Quota
) -> tuple[list[Group], int, dict]:
    """La page demandée, faite de versions remettables à RDT, et le total annoncé.

    Seules les vérifications nouvelles (appel à la source ou sonde) entament le
    budget : les verdicts en cache sont gratuits. Une page arrêtée par le budget
    ou le délai est plus courte ; la suivante reprend à la version où elle s'est
    arrêtée, pour n'en sauter aucune.

    Les limites du profil (``quota``) ne comptent que les versions remettables :
    une version morte laisse sa place, et une version dont la place est prise
    n'est pas vérifiée.
    """
    cursor = _resume_at(services, groups, pages, offset, quota)
    start, previous, unverified = cursor if cursor is not None else (0, 0, False)
    skip = offset if cursor is None else 0
    needed = skip + limit
    budget = services.settings.max_qualify + min(needed, 2 * MAX_LIMIT)
    started = time.monotonic()
    excluded: Counter[str] = Counter()
    verdicts: dict[str, Counter[str]] = {}
    stop_reason = "complete"
    usable: list[Group] = []
    position = start
    spent = 0
    budget_seconds = services.settings.qualify_budget_seconds
    members = [m for group in groups[start:] for m in group.members]
    with services.resolver.turn(budget_seconds, members) as turn:
        while position < len(groups) and len(usable) < needed:
            group = groups[position]
            if quota.full(group):
                position += 1
                continue
            if spent >= budget:
                break
            remaining_time = turn.deadline - time.monotonic()
            if remaining_time <= 0:
                stop_reason = "timeout"
                break
            try:
                result = await asyncio.wait_for(
                    services.resolver.qualify(
                        group.members, frozenset({ResolutionState.HOSTER_LINK})
                    ),
                    remaining_time,
                )
            except TimeoutError:
                services.resolver.expired(turn)
                stop_reason = "timeout"
                break
            position += 1
            spent += result.fresh
            excluded.update(result.excluded)
            for provider, counts in result.verdicts.items():
                verdicts.setdefault(provider, Counter()).update(counts)
            if result.usable:
                usable.append(group)
                quota.take(group)
            else:
                services.excluded.update(result.excluded)
    page = usable[skip : skip + limit]
    remaining = len(quota.within(groups[position:]))
    # Des versions d'une source hors délai ou en échec, sur cette page ou une
    # précédente, n'ont pas été vérifiées.
    unverified = unverified or bool(excluded["source_lente"] or excluded["source_en_echec"])
    # Le total est un majorant réel des groupes qualifiables, jamais un
    # nombre de places de pagination. Un curseur conserve le nombre réellement
    # retourné, distinct de l'offset virtuel des clients avançant de « limit ».
    total = previous + len(usable) + remaining
    next_offset = None
    if remaining and len(usable) >= skip:
        returned = previous + len(usable)
        following = {offset + limit}
        idle = position == start  # aucune progression sur cette page
        if not idle:
            # La suite avance toujours : après des pages vides, le nombre retourné
            # reste inférieur à l'offset demandé et ferait reculer le client.
            next_offset = returned if page and returned > offset else offset + limit
            following.add(next_offset)
        # Sans aucune progression, la suite est tout de même notée : sinon
        # « offset » ferait sauter autant de versions jamais rendues.
        identity = groups[position - 1].primary.id if position else None
        value = json.dumps(
            {
                "id": identity,
                "returned": returned,
                "taken": quota.taken,
                "idle": idle,
                "partial": unverified,
            }
        )
        for target in following - {offset}:
            kept = services.db.fetchone(
                "SELECT value FROM kv WHERE key = ? AND expires_at > ?",
                (f"page:{pages}:{target}", time.time()),
            )
            # La même question posée deux fois peut aller plus ou moins loin :
            # garder la suite la moins avancée. Un doublon est sans effet, un
            # résultat sauté est perdu. Une suite notée sans progression ne
            # remplace rien et cède la place à toute autre.
            if kept and (
                idle or (_returned(kept["value"]) < returned and not _idle(kept["value"]))
            ):
                continue
            services.db.execute(
                "INSERT OR REPLACE INTO kv (key, value, expires_at) VALUES (?, ?, ?)",
                (
                    f"page:{pages}:{target}",
                    value,
                    time.time() + services.settings.cache_ttl_positive,
                ),
            )
    if remaining and stop_reason == "complete":
        stop_reason = "page_limit" if len(usable) >= needed else "budget_exhausted"
    report = {
        "status": stop_reason,
        "groups_examined": position - start,
        "groups_total": len(groups),
        "offset": previous if cursor is not None else offset,
        "total_upper_bound": total,
        "next_offset": next_offset,
        "total_exact": remaining == 0 and not unverified,
        "sources_stalled": sorted(turn.stalled | turn.skipped),
        "groups_remaining": remaining,
        "groups_returned": len(page),
        "fresh_groups": spent,
        "excluded_candidates": dict(excluded),
        "resolution_verdicts": {p: dict(c) for p, c in verdicts.items()},
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
    return page, total, report


def _returned(cursor: str) -> int:
    try:
        return int(json.loads(cursor)["returned"])
    except (ValueError, KeyError, TypeError):
        return MAX_LIMIT * 1000  # illisible : la remplacer


def _idle(cursor: str) -> bool:
    try:
        return bool(json.loads(cursor).get("idle"))
    except (ValueError, AttributeError, TypeError):
        return True


def _resume_at(
    services: Services, groups: list[Group], pages: str, offset: int, quota: Quota
) -> tuple[int, int, bool] | None:
    """Position suivant la dernière version examinée pour la page précédente,
    nombre déjà rendu, et si des versions ont été laissées sans vérification."""
    if not offset:
        return None
    row = services.db.fetchone(
        "SELECT value FROM kv WHERE key = ? AND expires_at > ?",
        (f"page:{pages}:{offset}", time.time()),
    )
    if not row:
        return None
    try:
        cursor = json.loads(row["value"])
        identity, returned = cursor["id"], cursor["returned"]
        taken = cursor["taken"]
        unverified = bool(cursor.get("partial"))
        if not isinstance(returned, int) or returned < 0:
            return None
    except (ValueError, KeyError, TypeError):
        return None
    if identity is None:
        return (0, 0, unverified) if returned == 0 and quota.restore(taken) else None
    for i, group in enumerate(groups):
        if group.primary.id == identity and returned <= i + 1:
            return (i + 1, returned, unverified) if quota.restore(taken) else None
    return None


def _pages_key(services: Services, mode: str, params, limit: int, groups: list[Group]) -> str:
    """Une même recherche, sous les mêmes filtres, partage ses reprises de page."""
    criteria = [params.get(k) or "" for k in ("q", "imdbid", "tmdbid", "season", "ep", "cat")]
    # Ne pas reprendre un curseur si l'index ou l'ordre des éditions a changé.
    raw = json.dumps(
        [
            3,
            services.engine.fingerprint(services.arr_profile),
            mode,
            limit,
            *criteria,
            [[m.id for m in g.members] for g in groups],
        ]
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _item(services: Services, channel: ET.Element, stored: Stored) -> None:
    release = stored.release
    profile = services.arr_profile.id
    title = arr_title(stored)
    link = nzb_url(services, stored.id, profile)
    post = services.delivery.post_url(profile, stored.id, services.settings.release_base)
    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = title
    ET.SubElement(item, "guid", isPermaLink="false").text = f"ddlb-{stored.id}"
    ET.SubElement(item, "link").text = link
    ET.SubElement(item, "comments").text = post
    ET.SubElement(item, "pubDate").text = format_datetime(
        datetime.fromtimestamp(stored.published, UTC)
    )
    categories = categories_for(stored)
    ET.SubElement(item, "category").text = str(categories[-1])
    ET.SubElement(
        item, "enclosure", url=link, length=str(release.size or 0), type="application/x-nzb"
    )

    def attr(name: str, value: object) -> None:
        ET.SubElement(item, f"{{{NEWZNAB_NS}}}attr", name=name, value=str(value))

    for category in categories:
        attr("category", category)
    attr("guid", f"ddlb-{stored.id}")
    # Métadonnées déclarées : diagnostic de titres d'affichage identiques.
    attr("originaltitle", release.name)
    attr("provider", release.provider)
    for field in ("resolution", "source", "video_codec", "audio_codec", "hdr"):
        if value := getattr(release, field):
            attr(field, value)
    if release.languages:
        attr("languages", ",".join(release.languages))
    found = traits(release)
    if found.hdr:
        attr("hdr_formats", ",".join(found.hdr))
    if found.audio:
        attr("audio_formats", ",".join((*found.audio, *(["Atmos"] if found.atmos else []))))
    if found.channels:
        attr("audio_channels", found.channels)
    if found.subtitles:
        attr("subtitles", ",".join(found.subtitles))
    if release.size:
        attr("size", release.size)
    if release.imdb_id:
        attr("imdb", release.imdb_id.removeprefix("tt"))
    if release.tmdb_id:
        attr("tmdbid", release.tmdb_id)
    if release.season is not None:
        attr("season", release.season)
    if len(release.episodes) == 1:
        attr("episode", release.episodes[0])
    if any(t in release.languages for t in _FRENCH):
        attr("language", "French")


def quota_for(profile: Profile, query: SearchQuery | None) -> Quota:
    """Le flux des nouveautés n'est pas limité : il sert à découvrir, et cinq
    titres figeraient la veille de Sonarr et Radarr. Une recherche de saison
    compte les places épisode par épisode.
    """
    if query is None:
        return Quota(Profile(id=profile.id))
    season = query.season is not None and query.episode is None
    return Quota(profile.for_type(query.media_type), per_episode=season)


async def search(services: Services, mode: str, params) -> Response:
    try:
        limit = min(MAX_LIMIT, max(1, int(params.get("limit") or DEFAULT_LIMIT)))
        offset = max(0, int(params.get("offset") or 0))
        query = await build_query(services, mode, params)
    except ValueError:
        return error(201, "Incorrect parameter")
    wanted = _wanted_categories(params.get("cat"))
    profile = services.arr_profile
    search_result = None
    if query is None:
        groups = await services.engine.recent(profile)
        if mode == "movie":
            groups = [g for g in groups if g.primary.release.type == MediaType.MOVIE]
        elif mode == "tvsearch":
            groups = [g for g in groups if g.primary.release.type == MediaType.SERIES]
    else:
        search_result = await services.engine.search(profile, query)
        groups = search_result.groups
    groups = [g for g in groups if _matches_category(g.primary, wanted)]
    quota = quota_for(profile, query)
    pages = _pages_key(services, mode, params, limit, groups)
    page, total, qualification = await usable_groups(services, groups, offset, limit, pages, quota)
    request_id = uuid4().hex
    qualification.update(
        {
            "request_id": request_id,
            "mode": mode,
            "media_type": query.media_type if query else None,
            "season": query.season if query else None,
            "episode": query.episode if query else None,
            "search_cached": search_result.cached if search_result else None,
            "search_partial": search_result.partial if search_result else None,
            "provider_reports": [r.public() for r in search_result.reports]
            if search_result
            else [],
        }
    )
    if search_result and search_result.partial:
        qualification["total_exact"] = False
    services.last_qualification["newznab"] = qualification

    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "DDL Bridge FR"
    ET.SubElement(channel, "description").text = "Index DDL local"
    ET.SubElement(channel, "link").text = services.settings.internal_url
    ET.SubElement(
        channel,
        f"{{{NEWZNAB_NS}}}response",
        offset=str(qualification["offset"]),
        total=str(total),
    )
    for group in page:
        _item(services, channel, group.primary)
    response = _xml(rss, "application/rss+xml")
    response.headers["X-DDL-Qualification-Status"] = qualification["status"]
    response.headers["X-DDL-Request-ID"] = request_id
    response.headers["X-DDL-Total-Exact"] = str(qualification["total_exact"]).lower()
    if qualification["next_offset"] is not None:
        response.headers["X-DDL-Next-Offset"] = str(qualification["next_offset"])
    if search_result is not None:
        response.headers["X-DDL-Search-Partial"] = str(search_result.partial).lower()
        response.headers["X-DDL-Search-Cached"] = str(search_result.cached).lower()
    return response


@router.get("/api")
async def api(request: Request) -> Response:
    services: Services = request.app.state.services
    params = request.query_params
    if not same_secret(services.newznab_key, params.get("apikey")):
        return error(100, "Incorrect user credentials")
    mode = (params.get("t") or "").lower()
    if mode == "caps":
        return caps(services)
    if mode in ("search", "movie", "tvsearch", "tv-search"):
        return await search(services, "tvsearch" if mode == "tv-search" else mode, params)
    if not mode:
        return error(200, "Missing parameter")
    return error(203, "Function not available")


def build_nzb(stored: Stored, post_url: str) -> bytes:
    """NZB de liaison conforme à l'exemple « Direct downloads » de RDT Client."""
    title = arr_title(stored)
    root = ET.Element("nzb", xmlns=NZB_NS)
    head = ET.SubElement(root, "head")
    ET.SubElement(head, "meta", type="name").text = title
    ET.SubElement(head, "meta", type="x-ddl-post").text = post_url
    ET.SubElement(head, "meta", type="x-ddl-source").text = f"ddl-bridge/{stored.release.provider}"
    file = ET.SubElement(
        root, "file", poster="ddl-bridge", date=str(int(stored.published)), subject=title
    )
    ET.SubElement(ET.SubElement(file, "groups"), "group").text = "alt.binaries.ddl"
    segments = ET.SubElement(file, "segments")
    ET.SubElement(segments, "segment", bytes="1", number="1").text = f"{stored.id}@ddl.invalid"
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@router.api_route("/nzb/{release_id}.nzb", methods=["GET", "HEAD"])
async def nzb(release_id: str, request: Request) -> Response:
    services: Services = request.app.state.services
    params = request.query_params
    profile = params.get("profile", "")
    try:
        expires = int(params.get("exp", ""))
    except ValueError:
        return error(101, "Invalid link", 403)
    if not services.signer.verify(params.get("sig", ""), "nzb", release_id, profile, expires):
        return error(101, "Invalid link", 403)
    if expires < time.time():
        return error(300, "Link expired", 410)
    stored = services.engine.load(release_id)
    wanted = services.profiles.get(profile)  # profil supprimé : lien mort
    if stored is None or wanted is None or not services.engine.admits(wanted, stored):
        return error(300, "No such item", 404)
    headers = {"Content-Disposition": f'attachment; filename="{_safe(arr_title(stored))}.nzb"'}
    if request.method == "HEAD":  # un aperçu ne provoque jamais de remise
        return Response(media_type="application/x-nzb", headers=headers)
    if not services.settings.grab_supported:
        return error(900, "Automated grab unavailable: RDT debrid provider has no DDL support", 503)
    result = await services.resolver.qualify(
        services.siblings(stored, wanted),
        frozenset({ResolutionState.HOSTER_LINK}),
    )
    if not result.usable:
        services.excluded.update(result.excluded)
        return error(300, "Release currently unavailable", 410)
    if services.refusal(release_id, profile):  # retirée pendant la vérification
        return error(300, "Release currently unavailable", 410)
    post = services.delivery.post_url(profile, release_id, services.settings.release_base)
    services.delivery.expect(post, profile, release_id, arr_title(stored))
    log.info("NZB de liaison émis (release %s)", release_id[:8])
    return Response(build_nzb(stored, post), media_type="application/x-nzb", headers=headers)


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._+-]", "_", name)[:180] or "release"
