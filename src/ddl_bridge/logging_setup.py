"""Journalisation avec masquage des chaînes de requête, jetons et cookies."""

from __future__ import annotations

import logging
import re
import sys

_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # Chaîne de requête et fragment de toute URL ou chemin.
    (re.compile(r"(?<=[\w/.\-%])[?#][^\s\"']+"), "?<masqué>"),
    # Jeton du manifeste dans le chemin.
    (re.compile(r"/[^/\s\"']{16,}(?=/(?:manifest\.json|stream/))"), "/<jeton>"),
    (re.compile(r"(?<=/play/)[^/\s\"']+/[^\s\"']*"), "<opaque>/<fichier>"),
    (re.compile(r"(?<=/play/)(?!<opaque>)[^/\s\"']+"), "<opaque>"),
    # Avant la règle « clé=valeur », qui sinon ne masquerait que le schéma.
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), r"\1 <masqué>"),
    (
        re.compile(
            r"(?i)\b(apikey|api_key|token|password|sig|cookie|authorization)(\"?\s*[=:]\s*\"?)[^\s,\"'&}]+"
        ),
        r"\1\2<masqué>",
    ),
)


def redact(text: str) -> str:
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # Les traces réseau et HPACK peuvent exposer des URL ou en-têtes sensibles.
    for noisy in ("httpx", "httpcore", "h2", "hpack", "hyperframe", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers[:] = []
