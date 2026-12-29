"""Langue des titres de recherche : ``langue-RÉGION`` (``fr-FR``, ``en-US``).

Elle ne choisit que le titre demandé aux sources. Ce n'est pas un filtre audio.
"""

from __future__ import annotations

import re

DEFAULT_SEARCH_LANGUAGE = "fr-FR"
_TAG = re.compile(r"^([A-Za-z]{2})[-_]([A-Za-z]{2})$")


def normalize_language(value: str) -> str:
    """``fr_fr`` → ``fr-FR``. ValueError si ce n'est pas ``langue-RÉGION``."""
    match = _TAG.match(value.strip())
    if not match:
        raise ValueError("langue attendue sous la forme fr-FR, fr-CA, en-US, en-GB")
    return f"{match[1].lower()}-{match[2].upper()}"
