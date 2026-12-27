"""Clé d'hébergeur, alignée sur ``HostKey`` de rdt-client."""

from __future__ import annotations

from urllib.parse import urlsplit

_ALIASES = {"rg": "rapidgator", "nitro": "nitroflare", "ddl": "ddownload"}


def host_key(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    labels = [label for label in host.split(".") if label]
    name = labels[-2] if len(labels) >= 2 else host
    return _ALIASES.get(name, name)
