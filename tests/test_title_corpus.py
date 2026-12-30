"""Corpus comparatif de titres (REUSE-04) : ce que le noyau accepte et refuse.

La colonne ``ddlarr`` note ce que ferait la distance de Levenshtein de DDLArr
(``indexer/src/utils/text.ts`` au commit 76e9982, seuils 1, 2 ou 20 %) : elle
accepte des œuvres différentes, raison pour laquelle elle n'est pas reprise.
"""

from __future__ import annotations

import pytest

from ddl_bridge.sdk import Media, MediaType, Release, SearchQuery
from ddl_bridge.search.matching import reject_reason


def verdict(found: str, wanted: str, year: int = 2010, found_year: int | None = 2010):
    media = Media(type=MediaType.MOVIE, title=wanted, year=year)
    release = Release(ref="x", name=found, title=found, type=MediaType.MOVIE, year=found_year)
    return reject_reason(release, SearchQuery(media=media, media_type=MediaType.MOVIE))


SAME = [
    ("Amelie", "Amélie"),  # accents
    ("L Arnacoeur", "L'Arnacœur"),  # apostrophe et ligature
    ("LArnacoeur", "L'Arnacoeur"),  # apostrophe supprimée
    ("Howls Moving Castle", "Howl's Moving Castle"),
    ("Spiderman", "Spider-Man"),  # trait d'union
    ("XMen", "X-Men"),
    ("Mission Impossible", "Mission : Impossible"),  # ponctuation
    ("Wall E", "WALL·E"),
    ("Rocky 2", "Rocky II"),  # chiffres romains
    ("Fast and Furious", "Fast & Furious"),
    ("Up", "Up"),  # titre court
    ("1917", "1917"),
]

DIFFERENT = [
    # trouvé, demandé, DDLArr l'accepterait
    ("Heat", "Head", True),
    ("Alien", "Aliens", True),
    ("Coco", "Loco", True),
    ("Rocky 3", "Rocky 2", True),
    ("Cars 2", "Cars", True),
    ("The Descent", "The Decent", True),
    ("Life", "Lift", True),
    ("Saw V", "Saw X", True),
    ("Ted", "Tod", True),
    ("Matrix", "The Matrix", False),  # article omis : un alias le dirait
    ("Them", "The M", False),
    ("12", "1 2", False),  # deux nombres ne se collent pas
    ("X", "10", True),  # un titre d'un seul mot n'est pas un chiffre romain
]


@pytest.mark.parametrize(("found", "wanted"), SAME)
def test_the_same_work(found, wanted):
    assert verdict(found, wanted) is None


@pytest.mark.parametrize(("found", "wanted", "ddlarr"), DIFFERENT)
def test_another_work_is_refused(found, wanted, ddlarr):
    assert verdict(found, wanted) == "titre"


def test_remakes_and_unknown_years_are_still_refused():
    assert verdict("Spiderman", "Spider-Man", 2002, 2012) == "annee"
    assert verdict("Spiderman", "Spider-Man", 2002, None) == "annee_inconnue"


def test_a_contradicting_identifier_stays_eliminatory():
    media = Media(type=MediaType.MOVIE, imdb_id="tt0000001", title="Heat", year=1995)
    release = Release(
        ref="x", name="Heat", title="Heat", type=MediaType.MOVIE, year=1995, imdb_id="tt0000002"
    )
    assert reject_reason(release, SearchQuery(media=media)) == "identifiant"


def test_alternative_and_translated_titles_are_accepted():
    media = Media(
        type=MediaType.MOVIE,
        title="The Intouchables",
        titles=("The Intouchables", "Intouchables"),
        localized={"fr-FR": "Intouchables"},
        year=2011,
    )
    release = Release(
        ref="x", name="Intouchables", title="Intouchables", type=MediaType.MOVIE, year=2011
    )
    assert reject_reason(release, SearchQuery(media=media)) is None
