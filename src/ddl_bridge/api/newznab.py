"""Sortie Generic Newznab (pour Prowlarr) et NZB de liaison (pour RDT)."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import Counter
from datetime import UTC, date, datetime
from email.utils import format_datetime
from urllib.parse import urlencode
from uuid import uuid4
from xml.etree import ElementTree as ET

from fastapi import APIRouter, Request, Response

from ddl_bridge import __version__
from ddl_bridge.integrations.debrid_service import profile_allows, request_profile
from ddl_bridge.metadata.resolver import normalize_imdb
from ddl_bridge.parsing.release import parse_episode, parse_release
from ddl_bridge.parsing.text import dotted
from ddl_bridge.parsing.traits import traits
from ddl_bridge.profiles import Profile
from ddl_bridge.resolve import schedule
from ddl_bridge.resolve.pipeline import Package, Qualification
from ddl_bridge.sdk import InteractionSignal, Media, MediaType, ResolutionState, SearchQuery
from ddl_bridge.search.engine import Group, Stored
from ddl_bridge.search.ranking import Quota
from ddl_bridge.security import same_secret
from ddl_bridge.services import Services, accept_download

log = logging.getLogger("ddl_bridge.newznab")
router = APIRouter()

NEWZNAB_NS = "http://www.newznab.com/DTD/2010/feeds/attributes/"
NZB_NS = "http://www.newzbin.com/DTD/2003/nzb"
ET.register_namespace("newznab", NEWZNAB_NS)
MAX_LIMIT = 100  # accepté (l'interface de Prowlarr demande 100)
# La recherche /api est interactive : Prowlarr abandonne au bout de ~1 min. La
# qualification partage ``qualify_budget_seconds``, que la remise /nzb et le
# diagnostic peuvent vouloir larges (ou qu'une installation relève par variable
# d'environnement) ; on la plafonne pour cette seule sortie afin qu'une recherche
# reste rapide quelle que soit cette valeur. La remise, §3 et le Stream gardent la leur.
SEARCH_QUALIFY_BUDGET_CAP = 20.0
# Page annoncée. Sonarr et Radarr cessent de paginer à la première page plus
# courte : plus elle est petite, plus elle se remplit dans le délai (D49).
PAGE_SIZE = 50
DEFAULT_LIMIT = PAGE_SIZE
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
    ET.SubElement(root, "limits", max=str(PAGE_SIZE), default=str(DEFAULT_LIMIT))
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


def _year(value: str | None) -> int | None:
    """``year`` n'est pas annoncé dans les capacités : ni Prowlarr ni les Arr ne
    le transmettent (docs/upstream.md). Un client direct qui le donne est écouté."""
    year = _digits(value, r"([0-9]{4})")
    if year is not None and not 1870 <= year <= 2100:
        raise ValueError("annee invalide")
    return year


async def build_query(services: Services, mode: str, params) -> SearchQuery | None:
    """None : flux des nouveautés (aucun critère)."""
    text = (params.get("q") or "").strip()[:200] or None
    imdb = _imdb_id(params.get("imdbid"))
    tmdb = _tmdb_id(params.get("tmdbid"))
    season = _season(params.get("season"))
    episode = _episode(params.get("ep"))
    asked_year = _year(params.get("year"))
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
            # « Blade Runner 2049 » : un millésime pas encore venu, ou autre que
            # celui demandé à part, appartient au titre.
            titled = parsed.year is not None and (
                parsed.year > date.today().year + 1 or asked_year not in (None, parsed.year)
            )
            year = asked_year or (None if titled else parsed.year)
            if not titled:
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
        # L'année de l'identifiant prime sur celle de la demande.
        if asked_year and not media.year and media.type == MediaType.MOVIE:
            media = media.model_copy(update={"year": asked_year})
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


_GRAB_REFUSALS = {
    "debrideur_sans_ddl": "RDT debrid provider has no DDL support",
    "debrideur_non_configure": "no debrid provider configured in RDT Client",
    "compte_debrideur_refuse": "RDT debrid account refused",
    "hebergeurs_inconnus": "RDT debrid hosters unknown",
}


def _matches_category(stored: Stored, wanted: list[int]) -> bool:
    return not wanted or bool(set(categories_for(stored)) & set(wanted))


def _inspected_size(packages: list[Package]) -> int | None:
    """La taille constatée par la préqualification, pour une source qui n'en
    annonce pas : Sonarr et Radarr la comparent."""
    for package in packages:
        if all(r.via and r.size for r in package.resolutions):
            return sum(r.size or 0 for r in package.resolutions)
    return None


async def usable_groups(
    services: Services,
    groups: list[Group],
    offset: int,
    limit: int,
    pages: str,
    quota: Quota,
    sizes: dict[str, int],
) -> tuple[list[Group], int, dict]:
    """La page demandée, faite de versions remettables à RDT, et le total annoncé.

    Les sources sont vérifiées en parallèle (``resolve/schedule.py``). La reprise
    retient les versions déjà rendues et celles constatées mortes, pas une
    position : une version restée sans verdict revient à la page suivante.

    Les limites du profil (``quota``) ne comptent que les versions remettables :
    une version morte laisse sa place, et une version dont la place est prise
    n'est pas vérifiée.
    """
    cursor = _resume_at(services, pages, offset, quota, groups)
    emitted, dead, previous = cursor if cursor is not None else (set(), set(), 0)
    skip = offset if cursor is None else 0
    needed = skip + limit
    todo = [
        g
        for g in groups
        # Un miroir revenu depuis garde sa chance même si son pair était mort.
        if not any(m.id in emitted for m in g.members)
        and not all(m.id in dead for m in g.members)
        and not quota.full(g)
    ]

    def room(above: list[tuple[Group, Qualification]], group: Group) -> bool:
        trial, count = quota.copy(), 0
        for other, _ in above:
            if not trial.full(other):
                trial.take(other)
                count += 1
        return count < needed and not trial.full(group)

    started, asked = time.monotonic(), time.time()
    walk = await schedule.walk(
        services.resolver,
        todo,
        frozenset({ResolutionState.HOSTER_LINK}),
        budget=min(services.settings.qualify_budget_seconds, SEARCH_QUALIFY_BUDGET_CAP),
        gate=room,
        cap=services.settings.max_qualify + min(needed, 2 * MAX_LIMIT),
        first_success=True,
        accept=accept_download(await services.download_policy()),
    )
    excluded: Counter[str] = Counter()
    verdicts: dict[str, Counter[str]] = {}
    usable: list[Group] = []
    open_groups: list[Group] = []
    newly_dead: set[str] = set()
    pending: list[tuple[Group, Stored, InteractionSignal]] = []
    set_aside = 0  # refus peut-être passagers
    progressed = False  # un de ces refus vient d'être constaté
    decided = 0
    for index, group in enumerate(todo):
        result = walk.result(index)
        excluded.update(result.excluded)
        for provider, counts in result.verdicts.items():
            verdicts.setdefault(provider, Counter()).update(counts)
        outcome = walk.outcome(index, result)
        decided += outcome != "open"
        if outcome == "usable":
            if size := _inspected_size(result.packages):
                sizes[group.primary.id] = size
            for member in group.members:
                services.close_qualification_interaction(services.arr_profile, member)
        else:
            services.excluded.update(result.excluded)
            pending += [
                (group, member, signal)
                for member in group.members
                if (signal := result.interactions.get(member.id))
            ]
        if outcome == "dead":
            # Un refus peut-être passager n'est pas noté : la page suivante la
            # réexamine. Il ne compte pas non plus dans le total.
            if result.transient:
                set_aside += 1
                progressed |= bool(result.work)
            else:
                newly_dead |= {m.id for m in group.members}
        # Version principale retirée entre-temps : son lien ne serait pas honoré.
        elif outcome == "usable" and not services.resolver.retired(group.primary):
            if len(usable) < needed and not quota.full(group):
                usable.append(group)
                quota.take(group)
                for member in group.members:
                    services.close_qualification_interaction(services.arr_profile, member)
            else:
                open_groups.append(group)
        else:
            open_groups.append(group)
    for group, member, signal in pending:  # une équivalente retenue rend la demande vaine
        if quota.alternate_selected(group):
            services.close_qualification_interaction(services.arr_profile, member)
        else:
            services.record_qualification_interaction(services.arr_profile, member, signal)
    page = usable[skip:]
    remaining = quota.within(open_groups)
    # Le total est un majorant réel des groupes qualifiables, jamais un
    # nombre de places de pagination. Un curseur conserve le nombre réellement
    # retourné, distinct de l'offset virtuel des clients avançant de « limit ».
    total = previous + len(usable) + len(remaining)
    idle = not usable and not newly_dead and not progressed  # aucune progression
    next_offset = None
    if remaining and len(usable) >= skip:
        returned = previous + len(usable)
        following = {offset + limit}
        if not idle:
            # La suite avance toujours : après des pages vides, le nombre retourné
            # reste inférieur à l'offset demandé et ferait reculer le client.
            next_offset = returned if page and returned > offset else offset + limit
            following.add(next_offset)
        # Sans aucune progression, la suite est tout de même notée : sinon
        # « offset » ferait sauter autant de versions jamais rendues.
        value = json.dumps(
            {
                "emitted": sorted(emitted | {m.id for g in usable for m in g.members}),
                "dead": sorted(dead | newly_dead),
                "returned": returned,
                "taken": quota.taken,
                "chosen": list(quota.chosen),
                "idle": idle,
                "at": time.time(),
            }
        )
        for target in following - {offset}:
            kept = services.db.fetchone(
                "SELECT value FROM kv WHERE key = ? AND expires_at > ?",
                (f"page:{pages}:{target}", time.time()),
            )
            if kept and (idle or _keep(kept["value"], returned, asked)):
                continue
            services.db.execute(
                "INSERT OR REPLACE INTO kv (key, value, expires_at) VALUES (?, ?, ?)",
                (
                    f"page:{pages}:{target}",
                    value,
                    time.time() + services.settings.cache_ttl_positive,
                ),
            )
    status = "complete"
    if remaining:
        if walk.timed_out:
            status = "timeout"
        elif walk.capped:
            status = "budget_exhausted"
        elif len(usable) >= needed:
            status = "page_limit"
    report = {
        "status": status,
        "groups_examined": decided,
        "groups_total": len(groups),
        "offset": previous if cursor is not None else offset,
        "total_upper_bound": total,
        "next_offset": next_offset,
        "total_exact": not remaining and not set_aside and not walk.unverified(),
        "sources_stalled": walk.left_behind(),
        "groups_remaining": len(remaining),
        "groups_returned": len(page),
        "fresh_groups": len(walk.charged),
        "excluded_candidates": dict(excluded),
        "resolution_verdicts": {p: dict(c) for p, c in verdicts.items()},
        "qualification": walk.report(),
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
    return page, total, report


def _keep(cursor: str, returned: int, asked: float) -> bool:
    """La suite déjà notée l'emporte-t-elle sur celle d'une demande arrivée à
    ``asked`` et ayant rendu ``returned`` résultats ?

    Entre demandes qui se chevauchent, la moins avancée : un doublon est sans
    effet, un résultat sauté est perdu. Sinon la nouvelle : le client qui relance
    une recherche suit ce qu'il vient de recevoir, et non l'essai précédent.
    Une suite notée sans progression ne remplace rien et cède la place à toute
    autre.
    """
    try:
        kept = json.loads(cursor)
        return not kept["idle"] and kept["at"] >= asked and kept["returned"] < returned
    except (ValueError, KeyError, TypeError):
        return False  # illisible : la remplacer


def _resume_at(
    services: Services, pages: str, offset: int, quota: Quota, groups: list[Group]
) -> tuple[set[str], set[str], int] | None:
    """Versions déjà rendues ou constatées mortes avant cette page, et nombre
    de résultats rendus."""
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
        emitted, dead = set(cursor["emitted"]), set(cursor["dead"])
        returned, taken = cursor["returned"], cursor["taken"]
        chosen = cursor.get("chosen", [])
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(chosen, list) or not all(isinstance(x, str) for x in chosen):
        return None
    if not isinstance(returned, int) or returned < 0 or not quota.restore(taken):
        return None
    if quota.equivalent_editions:  # les éditions retenues écartent leurs équivalentes
        known = {g.primary.id: g.primary.release for g in groups}
        quota.chosen = {ident: known[ident] for ident in chosen if ident in known}
    return emitted, dead, returned


def _pages_key(services: Services, mode: str, params) -> str:
    """Une même recherche, sous les mêmes filtres, partage ses reprises de page,
    quelle que soit la taille demandée. La liste des versions n'en fait pas
    partie : la reprise les désigne par leur identifiant."""
    names = ("q", "imdbid", "tmdbid", "season", "ep", "cat", "year")
    criteria = [params.get(k) or "" for k in names]
    raw = json.dumps([5, services.engine.fingerprint(services.arr_profile), mode, *criteria])
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _item(
    services: Services, channel: ET.Element, stored: Stored, inspected: int | None = None
) -> None:
    release = stored.release
    size = release.size or inspected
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
    ET.SubElement(item, "enclosure", url=link, length=str(size or 0), type="application/x-nzb")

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
    if size:
        attr("size", size)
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
    return Quota(profile.for_type(query.media_type), per_episode=season, select_equivalent=True)


async def search(services: Services, mode: str, params) -> Response:
    try:
        limit = min(MAX_LIMIT, max(1, int(params.get("limit") or DEFAULT_LIMIT)))
        offset = max(0, int(params.get("offset") or 0))
        query = await build_query(services, mode, params)
    except ValueError:
        return error(201, "Incorrect parameter")
    wanted = _wanted_categories(params.get("cat"))
    profile = services.arr_profile
    request_profile(profile, query.media_type if query else None)
    search_result = None
    if query is None:
        groups = await services.engine.recent(profile, output="download")
        if mode == "movie":
            groups = [g for g in groups if g.primary.release.type == MediaType.MOVIE]
        elif mode == "tvsearch":
            groups = [g for g in groups if g.primary.release.type == MediaType.SERIES]
    else:
        search_result = await services.engine.search(profile, query, output="download")
        services.record_search_interactions(profile, query, search_result)
        groups = search_result.groups
    groups = [g for g in groups if _matches_category(g.primary, wanted)]
    quota = quota_for(profile, query)
    pages = _pages_key(services, mode, params)
    sizes: dict[str, int] = {}
    page, total, qualification = await usable_groups(
        services, groups, offset, limit, pages, quota, sizes
    )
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
        _item(services, channel, group.primary, sizes.get(group.primary.id))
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
    if (
        stored is None
        or wanted is None
        or not services.engine.admits(wanted, stored, output="download")
    ):
        return error(300, "No such item", 404)
    headers = {"Content-Disposition": f'attachment; filename="{_safe(arr_title(stored))}.nzb"'}
    if request.method == "HEAD":  # un aperçu ne provoque jamais de remise
        return Response(media_type="application/x-nzb", headers=headers)
    policy = await services.download_policy()
    if not policy.allowed:
        why = _GRAB_REFUSALS.get(policy.reason, "RDT Client capabilities unknown")
        return error(900, f"Automated grab unavailable: {why}", 503)
    with profile_allows(wanted):
        result = await services.resolver.qualify(
            services.siblings(stored, wanted),
            frozenset({ResolutionState.HOSTER_LINK}),
            # Résout le vrai lien : une recherche écourtée ne doit pas faire relire
            # un faux « mort » encore en cache (cf. UNRETAINED, pipeline).
            fresh=True,
            accept=accept_download(policy),
        )
    if not result.usable:
        services.excluded.update(result.excluded)
        return error(300, "Release currently unavailable", 410)
    if services.refusal(release_id, profile):  # retirée pendant la vérification
        return error(300, "Release currently unavailable", 410)
    post = services.delivery.post_url(profile, release_id, services.settings.release_base)
    if not services.delivery.expect(post, profile, release_id, arr_title(stored)):
        # Plutôt un échec visible dans Sonarr ou Radarr qu'une tâche jamais servie.
        return error(300, "Delivery cancelled from the console, retry later", 410)
    log.info("NZB de liaison émis (release %s)", release_id[:8])
    return Response(build_nzb(stored, post), media_type="application/x-nzb", headers=headers)


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._+-]", "_", name)[:180] or "release"
