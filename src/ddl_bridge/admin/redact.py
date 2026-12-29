"""Ce qu'on peut montrer d'une configuration : jamais une valeur sensible."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

HIDDEN = "•••"
_SENSITIVE = re.compile(
    r"pass|secret|token|key|auth|cookie|credential|header|user|login|session|bearer|signature",
    re.IGNORECASE,
)
# Ces clés désignent où lire un secret, sans le contenir.
_POINTERS = ("_file", "_env")
_ADDRESS = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://\S+")


def safe_url(value: str) -> str:
    """Schéma et hôte seulement : un jeton peut se cacher dans le chemin."""
    parts = urlsplit(value)
    netloc = parts.netloc.rpartition("@")[2]
    path = "/…" if parts.path not in ("", "/") else parts.path
    query = HIDDEN if parts.query or parts.fragment else ""
    return urlunsplit((parts.scheme, netloc, path, query, ""))


def scrub(text: str) -> str:
    """Retirer les adresses d'un texte écrit par une source ou par RDT."""
    return _ADDRESS.sub("…", text)


def safe_value(value: Any, key: str = "") -> Any:
    if key and _SENSITIVE.search(key) and not key.endswith(_POINTERS):
        return HIDDEN if value not in (None, "", (), [], {}, False, True) else value
    if isinstance(value, dict):
        return {str(k): safe_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [safe_value(v, key) for v in value]
    if isinstance(value, str) and "://" in value:
        return safe_url(value)
    return value
