"""Normalisation de titres. Adapté de WACustom (MIT), ``utils/helpers.py``."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit

_APOSTROPHES = str.maketrans({"’": "'", "`": "'", "´": "'"})


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")


def normalize_title(text: str | None) -> str:
    if not text:
        return ""
    value = strip_accents(text.translate(_APOSTROPHES).lower())
    value = value.replace("œ", "oe").replace("æ", "ae").replace("&", " and ")
    value = re.sub(r"'", " ", value)
    value = "".join(c if c.isalnum() else " " for c in value)
    return " ".join(value.split())


def dotted(text: str) -> str:
    """Titre au format « scène » : mots séparés par des points, sans accents."""
    value = strip_accents(text.translate(_APOSTROPHES)).replace("&", "and")
    value = value.replace("'", "")
    return ".".join(re.findall(r"[A-Za-z0-9]+", value))


def parse_size(value: str | int | float | None) -> int | None:
    """« 4,2 Go », « 700 MB », 123 → octets. None si inconnu."""
    if value is None:
        return None
    if isinstance(value, int | float):
        return int(value) if value > 0 else None
    text = value.strip().replace(",", ".").replace("\xa0", " ")
    if text.isdigit():
        return int(text) or None
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([KMGT])i?\s*[oOBb]", text, re.IGNORECASE)
    if not match:
        return None
    power = "KMGT".index(match.group(2).upper()) + 1
    size = int(float(match.group(1)) * 1024**power)
    return size or None


def clean_url(url: str) -> bool:
    """Une seule URL, lisible : ni retour à la ligne ni caractère de contrôle, qui
    feraient passer deux liens pour un seul chez RDT."""
    if any(ord(c) < 32 or ord(c) == 127 for c in url) or url.splitlines() != [url]:
        return False
    try:
        urlsplit(url)
    except ValueError:
        return False
    return True
