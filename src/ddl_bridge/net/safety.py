"""Contrôle des destinations : SSRF, DNS rebinding, métadonnées cloud, IPv6.

La résolution DNS est faite ici, chaque adresse est vérifiée, puis la connexion
est ouverte vers l'adresse vérifiée (et non vers le nom), ce qui ferme la
fenêtre de rebinding. Le SNI et l'en-tête Host restent le nom d'origine.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpcore

from ddl_bridge.parsing.text import clean_url

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_METADATA = frozenset(
    ipaddress.ip_address(value)
    for value in ("169.254.169.254", "169.254.170.2", "100.100.100.200", "fd00:ec2::254")
)


class BlockedDestination(Exception):
    """Destination refusée. Le message ne contient pas l'URL complète."""


def _embedded_v4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    if ip.ipv4_mapped:
        return ip.ipv4_mapped
    if ip.sixtofour:
        return ip.sixtofour
    if ip.teredo:
        return ip.teredo[1]
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def classify_ip(value: str) -> str:
    """``public``, ``private`` (exception configurable) ou ``forbidden``."""
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return "forbidden"
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = _embedded_v4(ip)
        if embedded is not None:
            return classify_ip(str(embedded))
    if ip in _METADATA or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return "forbidden"
    if ip.is_global:
        return "public"
    if ip.is_loopback or ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10"):
        return "private"
    return "forbidden"


def origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    default = 443 if parts.scheme == "https" else 80
    return parts.scheme, (parts.hostname or "").lower(), parts.port or default


def host_matches(host: str, domain: str) -> bool:
    host, domain = host.lower().rstrip("."), domain.lower().rstrip(".")
    return host == domain or host.endswith("." + domain)


@dataclass(frozen=True)
class HostPolicy:
    """``allowed_domains=None`` : tout domaine public. Vide : aucun domaine.

    ``private_hosts`` : noms exacts (intégrations configurées) autorisés à
    résoudre vers une adresse privée ou de boucle locale. Ils sont aussi
    considérés comme autorisés.
    """

    allowed_domains: tuple[str, ...] | None = None
    private_hosts: frozenset[str] = field(default_factory=frozenset)

    def check_url(self, url: str) -> str:
        if not clean_url(url):
            raise BlockedDestination("URL illisible")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise BlockedDestination("schéma non autorisé")
        if parts.username or parts.password:
            raise BlockedDestination("identifiants dans l'URL refusés")
        host = (parts.hostname or "").lower().rstrip(".")
        if not host:
            raise BlockedDestination("hôte manquant")
        try:
            _ = parts.port
        except ValueError as exc:
            raise BlockedDestination("port invalide") from exc
        if (
            self.allowed_domains is not None
            and host not in self.private_hosts
            and not any(host_matches(host, d) for d in self.allowed_domains)
        ):
            raise BlockedDestination("domaine hors de la liste autorisée")
        return host

    def check_ips(self, host: str, ips: Iterable[str]) -> list[str]:
        addresses = list(dict.fromkeys(ips))
        if not addresses:
            raise BlockedDestination("aucune adresse")
        private_ok = host.lower().rstrip(".") in self.private_hosts
        for address in addresses:
            kind = classify_ip(address)
            if kind == "forbidden" or (kind == "private" and not private_ok):
                raise BlockedDestination("adresse réseau interdite")
        return addresses

    async def check_destination(self, url: str, timeout: float = 5.0) -> None:
        """Contrôle complet d'une URL à rendre sans la télécharger : adresse
        actuelle du nom comprise.
        """
        host = self.check_url(url)
        port = origin(url)[2] or 443
        try:
            addresses = await asyncio.wait_for(resolve_host(host, port), timeout)
        except (OSError, TimeoutError) as exc:
            raise BlockedDestination("résolution DNS impossible") from exc
        self.check_ips(host, addresses)


async def resolve_host(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


class GuardedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, policy: HostPolicy) -> None:
        self.policy = policy
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addresses = await asyncio.wait_for(resolve_host(host, port), timeout)
        except (OSError, TimeoutError) as exc:
            raise httpcore.ConnectError("résolution DNS impossible") from exc
        checked = self.policy.check_ips(host, addresses)
        error: Exception | None = None
        for address in checked[:3]:
            try:
                return await self._inner.connect_tcp(
                    address, port, timeout, local_address, socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                error = exc
        raise error or httpcore.ConnectError("connexion impossible")

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise BlockedDestination("socket Unix interdit")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)
