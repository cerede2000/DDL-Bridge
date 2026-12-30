"""Ce que la sortie Stream peut remettre à un lecteur, et sous quelle forme.

Le bridge ne transporte jamais de média : il donne une adresse que le lecteur
(ou le proxy qu'il choisit) ouvre lui-même, avec au plus quelques en-têtes sans
secret, ou une redirection vers elle. La même décision sert au décompte et à la
sortie : un fichier écarté l'est avec un motif.
"""

from __future__ import annotations

import re
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from ddl_bridge.integrations.debrid_delivery import ARCHIVE_NAME, MEDIA_NAME
from ddl_bridge.parsing.release import parse_release
from ddl_bridge.resolve.pipeline import Package
from ddl_bridge.sdk import Candidate, MediaType, Resolution, ResolutionState

# En-têtes de lecture qu'un lecteur peut recevoir. Tout autre (cookie,
# Authorization, clé, jeton) rend la source indisponible : il n'est ni donné ni
# retiré en silence.
PLAYBACK_HEADERS = {
    "user-agent": "User-Agent",
    "referer": "Referer",
    "origin": "Origin",
    "accept": "Accept",
    "accept-language": "Accept-Language",
}
MAX_HEADER = 512
_PRINTABLE = re.compile(r"[\x20-\x7e]+")
# Extensions d'archive lisibles dans une adresse ; « .001 » y serait trompeur.
_ARCHIVE_EXT = re.compile(r"\.(rar|r\d\d|zip|7z|tar|gz|iso|img)$", re.IGNORECASE)


def url_name(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1])


def hoster_name(candidate: Candidate, url: str, release_name: str) -> str:
    """Nom du fichier derrière un lien d'hébergeur : annoncé, lu dans l'adresse
    (souvent « film.mkv.html »), sinon celui de la release."""
    name = candidate.filename or url_name(url)
    name = re.sub(r"\.html?$", "", name, flags=re.IGNORECASE)
    if MEDIA_NAME.search(name) or ARCHIVE_NAME.search(name):
        return name
    return f"{release_name}.mkv"


def matches_episode(candidate: Candidate, season: int | None, episode: int | None) -> bool:
    parsed = parse_release(candidate.filename or url_name(candidate.url))
    return parsed.season == season and episode in parsed.episodes


def names_another_episode(episode: tuple[int, int] | None, *names: str | None) -> bool:
    """Un nom de fichier (ou d'adresse) annonce-t-il un autre épisode ?"""
    if episode is None:
        return False
    season, number = episode
    return any(
        bool(found.episodes)
        and (found.season not in (None, season) or number not in found.episodes)
        for found in (parse_release(name) for name in names if name)
    )


def hoster_url(resolution: Resolution) -> str:
    """Ce qui dit l'hébergeur : pour un lien virtuel, son hébergeur réel."""
    return f"https://{resolution.host}/" if resolution.via else resolution.url or ""


def _plain_url(value: str, *, origin_only: bool) -> bool:
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - lève ValueError si illisible
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        return False
    return not origin_only or parts.path == ""


def playback_headers(headers: dict[str, str]) -> dict[str, str] | None:
    """Les en-têtes à donner au lecteur ; None si l'un d'eux ne peut pas sortir
    du bridge. Un ``Referer`` à paramètres peut porter un jeton : refusé."""
    found: dict[str, str] = {}
    for name, value in headers.items():
        known = PLAYBACK_HEADERS.get(name.strip().lower())
        if known is None or known in found:
            return None
        value = value.strip()
        if len(value) > MAX_HEADER or not _PRINTABLE.fullmatch(value):
            return None
        if known == "Referer" and not _plain_url(value, origin_only=False):
            return None
        if known == "Origin" and not _plain_url(value, origin_only=True):
            return None
        found[known] = value
    return found


def reachable_by_player(url: str, *, demo: bool = False) -> bool:
    """Un nom de service Docker n'est pas lisible depuis un téléviseur."""
    host = (urlsplit(url).hostname or "").lower()
    return demo or "." in host or ":" in host or host == "localhost"


@dataclass(frozen=True)
class Offer:
    """Un fichier que le lecteur peut recevoir."""

    package: Package
    candidate: Candidate
    resolution: Resolution
    headers: dict[str, str] = field(default_factory=dict)
    on_demand: bool = False  # lien d'hébergeur : débloqué quand le lecteur l'ouvre

    @property
    def deferred(self) -> bool:
        """Adresse du bridge, qui redirige au moment de la lecture. Jamais avec des
        en-têtes : une redirection ne garantit pas qu'ils suivent."""
        return self.on_demand or bool(self.resolution.expires_at and not self.headers)


def offer(
    package: Package,
    *,
    season: int | None,
    episode: int | None,
    debrid: bool,
    virtual_allowed: bool,
    demo: bool = False,
) -> Offer | str:
    """L'offre d'un conditionnement vérifié, sinon le motif. Sans appel réseau.

    ``debrid`` : le bridge sait obtenir l'adresse d'un lien d'hébergeur.
    ``virtual_allowed`` : un lien virtuel a été obtenu avec le compte qui le
    débloquera.
    """
    if len(package.candidates) != 1:
        return "archive_multipartie"
    candidate, resolution = package.candidates[0], package.resolutions[0]
    release = package.member.release
    wanted = (season, episode) if season is not None and episode is not None else None
    is_pack = release.type == MediaType.SERIES and not release.episodes
    if is_pack and not matches_episode(candidate, season, episode):
        return "autre_episode"
    url = resolution.url or ""
    if names_another_episode(wanted, url_name(url), candidate.filename, resolution.filename):
        return "autre_episode"
    if resolution.state == ResolutionState.HOSTER_LINK:
        name = resolution.filename or hoster_name(candidate, url, release.name)
        if ARCHIVE_NAME.search(name):
            return "archive"
        if not debrid:
            return "hebergeur_sans_debrideur"
        if resolution.via and not virtual_allowed:
            return "reference_d_un_autre_compte"
        return Offer(package, candidate, resolution, on_demand=True)
    if _ARCHIVE_EXT.search(candidate.filename or url_name(url)):
        return "archive"
    headers: dict[str, str] = {}
    if resolution.needs_headers:
        # Exigés mais inconnus : l'adresse nue serait refusée au lecteur.
        allowed = playback_headers(resolution.headers) if resolution.headers else None
        if allowed is None:
            return "entetes_non_transmissibles"
        headers = allowed
    if not reachable_by_player(url, demo=demo):
        return "adresse_injoignable_par_le_lecteur"
    return Offer(package, candidate, resolution, headers=headers)


class PlayLog:
    """Les demandes de lecture différée : motifs et dernières demandes, sans
    adresse ni titre. Le bridge ne voit pas la lecture elle-même."""

    def __init__(self) -> None:
        self.refusals: Counter[str] = Counter()
        self.recent: deque[dict] = deque(maxlen=50)

    def add(self, **entry: object) -> None:
        self.recent.append({"at": int(time.time()), **entry})

    def status(self) -> dict:
        return {"refusals": dict(self.refusals), "recent": list(self.recent)}
