"""Hébergeurs pris en charge par un débrideur, d'après ses listes publiques.

Aucune clé n'est utilisée ici : ces listes ne disent ni l'accès du compte ni ses
quotas, qui restent donc inconnus. Formats relevés le 2026-12-29 :

- AllDebrid ``GET /v4/hosts`` : ``data.hosts{nom: {domains, status?}}`` ;
- Real-Debrid ``GET /rest/1.0/hosts`` (``{domaine: {id, name}}``) et
  ``/hosts/domains`` (liste plate, sans hébergeur) ;
- TorBox ``GET /v1/api/webdl/hosters`` : ``data[{name, domains, status, type}]`` ;
- Debrid-Link ``GET /api/v2/downloader/hosts`` : format repris de rdt-client
  (``value[{name, domains, status}]``), non vérifié en direct.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from ddl_bridge.net.http import DomainLimiter, FetchError, RateLimited, SafeHttp, parse_retry_after
from ddl_bridge.net.safety import BlockedDestination, HostPolicy

OFFICIAL_APIS = {
    "alldebrid": "https://api.alldebrid.com",
    "realdebrid": "https://api.real-debrid.com",
    "torbox": "https://api.torbox.app",
    "debridlink": "https://debrid-link.fr",
}
MAX_HOSTERS = 2000
MAX_DOMAINS = 8000
MAX_LIST_BYTES = 8 * 1024 * 1024
_DOMAIN = re.compile(
    r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}"
)


@dataclass(frozen=True)
class Hoster:
    """``None`` : le débrideur ne le dit pas. Ce n'est ni oui ni non."""

    name: str
    domains: tuple[str, ...]
    operational: bool | None = None
    accessible: bool | None = None
    quota_sufficient: bool | None = None

    @property
    def status(self) -> str:
        if self.operational is False:
            return "unavailable"
        if self.quota_sufficient is False:
            return "quota_exceeded"
        return "available" if self.operational else "unknown"


@dataclass(frozen=True)
class HosterList:
    hosters: tuple[Hoster, ...] = ()
    unassigned: tuple[str, ...] = ()  # domaines pris en charge, hébergeur non dit


class DiscoveryError(Exception):
    """``status`` : l'un des états des capacités. Message sans URL ni secret.
    ``known`` : ce qui a tout de même été appris (le débrideur actif)."""

    def __init__(self, status: str, retry_after: float | None = None, known: Any = None) -> None:
        super().__init__(status)
        self.status = status
        self.retry_after = retry_after
        self.known = known


def domain(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip().lower().rstrip(".")
    return name if _DOMAIN.fullmatch(name) else None


def domains(values: object) -> tuple[str, ...]:
    if not isinstance(values, list):
        return ()
    found = [d for value in values[:MAX_DOMAINS] if (d := domain(value))]
    return tuple(dict.fromkeys(found))


def flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _listing(hosters: list[Hoster], unassigned: tuple[str, ...] = ()) -> HosterList:
    if not hosters and not unassigned:
        raise DiscoveryError("invalid_response")  # une liste vide n'est pas crédible
    return HosterList(tuple(hosters[:MAX_HOSTERS]), unassigned[:MAX_DOMAINS])


def parse_alldebrid(data: Any) -> HosterList:
    payload = data.get("data") if isinstance(data, dict) else None
    hosts = payload.get("hosts") if isinstance(payload, dict) else None
    if not isinstance(hosts, dict) or data.get("status") != "success":
        raise DiscoveryError("invalid_response")
    found = [
        Hoster(str(name), listed, operational=flag(entry.get("status")))
        for name, entry in hosts.items()
        if isinstance(entry, dict) and (listed := domains(entry.get("domains")))
    ]
    return _listing(found)


def parse_realdebrid(hosts: Any, all_domains: Any) -> HosterList:
    if not isinstance(hosts, dict) or not isinstance(all_domains, list | None):
        raise DiscoveryError("invalid_response")
    found = []
    for key, entry in hosts.items():
        main = domain(key)
        if main and isinstance(entry, dict):
            name = entry.get("name")
            found.append(Hoster(name if isinstance(name, str) else main, (main,)))
    known = {d for hoster in found for d in hoster.domains}
    return _listing(found, tuple(d for d in domains(all_domains or []) if d not in known))


def parse_torbox(data: Any) -> HosterList:
    entries = data.get("data") if isinstance(data, dict) else None
    if not isinstance(entries, list) or data.get("success") is not True:
        raise DiscoveryError("invalid_response")
    found = [
        Hoster(entry["name"], listed, operational=flag(entry.get("status")))
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("name"), str)
        and entry.get("type", "hoster") == "hoster"  # pas les sites de vidéo
        and (listed := domains(entry.get("domains")))
    ]
    return _listing(found)


def parse_debridlink(data: Any) -> HosterList:
    if not isinstance(data, dict):
        raise DiscoveryError("invalid_response")
    if data.get("success") is False:  # liste réservée aux comptes : indécouvrable
        raise DiscoveryError("discovery_unsupported")
    entries = data.get("value")
    if not isinstance(entries, list):
        raise DiscoveryError("invalid_response")
    found = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        status = entry.get("status")
        if listed := domains(entry.get("domains")):
            operational = status >= 1 if type(status) is int else None
            found.append(Hoster(entry["name"], listed, operational=operational))
    return _listing(found)


class PublicHosterLists:
    """Lecture des listes publiques, avec les protections réseau habituelles."""

    def __init__(self, apis: dict[str, str] | None = None, *, timeout: float = 15.0) -> None:
        self.apis = {**OFFICIAL_APIS, **(apis or {})}
        self.timeout = timeout
        self.limiter = DomainLimiter(2)
        self._clients: dict[str, SafeHttp] = {}

    async def close(self) -> None:
        for client in self._clients.values():
            await client.close()
        self._clients.clear()

    def _client(self, provider: str) -> SafeHttp:
        client = self._clients.get(provider)
        if client is None:
            host = urlsplit(self.apis[provider]).hostname or ""
            # Seule une adresse remplacée par l'administrateur (recette) peut
            # désigner un hôte privé.
            replaced = self.apis[provider] != OFFICIAL_APIS[provider]
            policy = HostPolicy((host,), frozenset({host}) if replaced else frozenset())
            client = self._clients[provider] = SafeHttp(
                policy, self.limiter, timeout=self.timeout, max_attempts=1
            )
        return client

    async def _get(self, provider: str, path: str) -> Any:
        url = self.apis[provider].rstrip("/") + path
        try:
            response = await self._client(provider).get(url, max_bytes=MAX_LIST_BYTES)
        except RateLimited as exc:
            raise DiscoveryError("rate_limited", exc.retry_after) from None
        except (FetchError, BlockedDestination):
            raise DiscoveryError("provider_unavailable") from None
        if response.status == 429:
            retry = parse_retry_after(response.headers.get("retry-after"))
            raise DiscoveryError("rate_limited", retry)
        if response.status in (401, 403) and provider == "debridlink":
            raise DiscoveryError("discovery_unsupported")
        if response.status != 200:
            raise DiscoveryError("provider_unavailable")
        try:
            return response.json()
        except ValueError:
            raise DiscoveryError("invalid_response") from None

    async def fetch(self, provider: str) -> HosterList:
        if provider == "alldebrid":
            return parse_alldebrid(await self._get(provider, "/v4/hosts"))
        if provider == "realdebrid":
            hosts = await self._get(provider, "/rest/1.0/hosts")
            every = await self._get(provider, "/rest/1.0/hosts/domains")
            return parse_realdebrid(hosts, every)
        if provider == "torbox":
            return parse_torbox(await self._get(provider, "/v1/api/webdl/hosters"))
        if provider == "debridlink":
            return parse_debridlink(await self._get(provider, "/api/v2/downloader/hosts"))
        raise DiscoveryError("unsupported")
