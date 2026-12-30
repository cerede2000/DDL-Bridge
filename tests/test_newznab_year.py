"""REUSE-05 : ``year`` explicite, année dans le titre, titres à chiffres."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ddl_bridge.api.newznab import _pages_key, build_query
from ddl_bridge.sdk import Media, MediaType


def services(year: int | None = 2017):
    async def resolve(media_type, imdb_id, tmdb_id):
        return Media(type=media_type, imdb_id=imdb_id, title="Blade Runner 2049", year=year)

    return SimpleNamespace(metadata=SimpleNamespace(resolve=resolve))


async def asked(mode="movie", **params):
    return await build_query(services(), mode, params)


@pytest.mark.parametrize(
    ("params", "title", "year"),
    [
        # Radarr ajoute l'année au texte : le titre à chiffres reste entier.
        ({"q": "Blade Runner 2049 2017"}, "Blade Runner 2049", 2017),
        # Sans année ajoutée, un millésime à venir n'en est pas une.
        ({"q": "Blade Runner 2049"}, "Blade Runner 2049", None),
        ({"q": "Blade Runner 2049", "year": "2017"}, "Blade Runner 2049", 2017),
        ({"q": "Summer of 2010", "year": "2019"}, "Summer of 2010", 2019),
        ({"q": "Heat 1995", "year": "1995"}, "Heat", 1995),
        ({"q": "Heat", "year": "1995"}, "Heat", 1995),
        ({"q": "1917"}, "1917", None),
    ],
)
async def test_year_and_numbered_titles(params, title, year):
    query = await asked(**params)
    if year is None:
        assert query.media is None and query.text == title
    else:
        assert (query.media.title, query.media.year) == (title, year)


async def test_the_identifier_year_wins_over_the_requested_one():
    query = await asked(imdbid="tt1856101", year="1999")
    assert query.media.year == 2017
    lacking = await build_query(services(None), "movie", {"imdbid": "tt1856101", "year": "2017"})
    assert lacking.media.year == 2017


async def test_a_series_year_is_not_used_for_matching():
    query = await build_query(services(None), "tvsearch", {"imdbid": "tt0000001", "year": "2017"})
    assert query.media.type == MediaType.SERIES and query.media.year is None


@pytest.mark.parametrize("value", ["17", "abcd", "1700", "2200"])
async def test_an_impossible_year_is_refused(value):
    with pytest.raises(ValueError):
        await asked(q="Heat", year=value)


def test_each_year_has_its_own_page_cursors():
    engine = SimpleNamespace(fingerprint=lambda profile: "p")
    services_ = SimpleNamespace(engine=engine, arr_profile=None)
    keys = {
        _pages_key(services_, "movie", {"q": "Dune", "year": year}) for year in ("1984", "2021")
    }
    assert len(keys) == 2
