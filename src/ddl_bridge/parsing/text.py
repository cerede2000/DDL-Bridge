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


# « II » à « X » : « V » seul ou en tête reste un mot (« V pour Vendetta »).
_ROMAN = {
    "ii": "2",
    "iii": "3",
    "iv": "4",
    "v": "5",
    "vi": "6",
    "vii": "7",
    "viii": "8",
    "ix": "9",
    "x": "10",
}
# Un article entier reste un mot (« Them » n'est pas « The M ») ; « l' » se colle.
_ARTICLES = frozenset(("the", "a", "an", "le", "la", "les", "un", "une"))


def title_key(text: str | None) -> str:
    """Clé de comparaison de deux titres : accents, apostrophes, ponctuation,
    espaces et numéros romains ignorés. Égalité seulement, aucune ressemblance.

    Elle ne sert jamais à l'identité d'une édition, qui garde
    ``normalize_title`` (les GUID publiés en dépendent)."""
    words = normalize_title(text).split()
    key = ""
    for index, word in enumerate(words):
        word = _ROMAN.get(word, word) if index else word
        # Deux nombres voisins ne se collent pas : « 1 2 » n'est pas « 12 ».
        if (index and words[index - 1] in _ARTICLES) or (key[-1:].isdigit() and word[:1].isdigit()):
            key += " "
        key += word
    return key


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
