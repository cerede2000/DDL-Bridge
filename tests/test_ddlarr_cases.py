"""Cas d'essai adaptés de DDLArr Suite (MIT) au commit 76e9982 : stratégies de
``indexer/test`` rejouées sur les fonctions communes du SDK et le moteur, avec
des données synthétiques. Voir ``docs/ETUDE-DDLARR.md``.
"""

from __future__ import annotations

import pytest

from conftest import catalog_provider
from ddl_bridge.profiles import Profile
from ddl_bridge.sdk import (
    Media,
    MediaType,
    SearchQuery,
    parse_episode,
    parse_release,
    parse_size,
    release_from_name,
)
from test_search import entry, names


@pytest.mark.parametrize(
    ("name", "resolution", "source"),
    [  # base.test.ts : parseQuality
        ("Heat [HDLIGHT 1080p]", "1080p", "HDLight"),
        ("Dune 2160p MULTI", "2160p", None),
        ("Film 4K", "2160p", None),
        ("Serie - Saison 2 - MULTI 4K UHD", "2160p", None),
        ("Serie HDTV 720p", "720p", "HDTV"),
        ("Film WEB-DL", None, "WEB-DL"),
        ("Film BluRay", None, "BluRay"),
        ("Film DVDRip", None, "DVDRip"),
        ("Sans qualite", None, None),
    ],
)
def test_quality(name, resolution, source):
    parsed = parse_release(name)
    assert (parsed.resolution, parsed.source) == (resolution, source)


@pytest.mark.parametrize(
    ("name", "languages"),
    [  # base.test.ts : parseLanguage ; « VF » reste « VF », audio français.
        ("Heat MULTI (TRUEFRENCH/VFF)", ("TRUEFRENCH", "VFF", "MULTI")),
        ("Serie VOSTFR", ("VOSTFR",)),
        ("Film VFQ", ("VFQ",)),
        ("The Lowdown - Saison 2 - VF HD", ("VF",)),
        ("Film VF2", ("VF",)),
        ("Film", ()),
    ],
)
def test_languages(name, languages):
    assert parse_release(name).languages == languages


def test_seasons_episodes_and_sizes():
    assert parse_episode("Show S02E05")[:2] == (2, (5,))
    assert parse_episode("Show - Saison 3")[:2] == (3, ())
    assert parse_episode("Film")[:2] == (None, ())
    assert parse_size("4.2 Go") == int(4.2 * 1024**3)
    assert parse_size("700,5 Mo") == int(700.5 * 1024**2)
    assert parse_size("1 TB") == 1024**4
    assert parse_size("n/a") is None  # inconnu, jamais zéro inventé


def test_explicit_source_data_wins_over_the_name():
    release = release_from_name(
        "r1", "Heat.1995.720p.WEB", resolution="4K", size="4,2 Go", year=None
    )
    assert (release.resolution, release.year, release.size) == ("2160p", 1995, int(4.2 * 1024**3))


async def build(bridge_factory, tmp_path, entries):
    provider = catalog_provider(tmp_path, entries, name="source0")
    return (await bridge_factory([provider])).services


async def test_an_episode_search_gets_the_episode_and_its_season_pack(bridge_factory, tmp_path):
    # loadix-scraper.test.ts : ni série complète, ni autre saison.
    services = await build(
        bridge_factory,
        tmp_path,
        [
            entry("e", "Show.S05E03.2160p.MULTI"),
            entry("pack", "Show.S05.1080p.MULTI.VFF"),
            entry("other", "Show.S04E03.1080p"),
            entry("all", "Show.Complete.Series.1080p"),
        ],
    )
    media = Media(type=MediaType.SERIES, title="Show")
    query = SearchQuery(media=media, media_type=MediaType.SERIES, season=5, episode=3)
    assert names(await services.engine.search(Profile(), query)) == [
        "Show.S05.1080p.MULTI.VFF",
        "Show.S05E03.2160p.MULTI",
    ]


async def test_identifiers_are_decisive(bridge_factory, tmp_path):
    # loadix-scraper.test.ts : un identifiant contradictoire écarte, même titre égal.
    services = await build(
        bridge_factory,
        tmp_path,
        [
            entry("a", "Heat.1995.1080p", imdb_id="tt0113277"),
            entry("b", "Heat.1995.720p", imdb_id="tt9999999"),
        ],
    )
    media = Media(type=MediaType.MOVIE, imdb_id="tt0113277", title="Heat", year=1995)
    query = SearchQuery(media=media, media_type=MediaType.MOVIE)
    assert names(await services.engine.search(Profile(), query)) == ["Heat.1995.1080p"]


async def test_a_french_title_is_accepted_through_the_known_titles(bridge_factory, tmp_path):
    # zonetelecharger.test.ts : « Le Solitaire » pour Thief.
    services = await build(bridge_factory, tmp_path, [entry("a", "Le.Solitaire.1981.FRENCH")])
    media = Media(type=MediaType.MOVIE, title="Thief", titles=("Thief", "Le Solitaire"), year=1981)
    query = SearchQuery(media=media, media_type=MediaType.MOVIE)
    assert names(await services.engine.search(Profile(), query)) == ["Le.Solitaire.1981.FRENCH"]


async def test_links_sharing_a_long_prefix_keep_distinct_guids(bridge_factory, tmp_path):
    # torznab-routes.test.ts : l'identité ne vient pas de l'adresse.
    prefix = "https://1fichier.com/?aaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    services = await build(
        bridge_factory,
        tmp_path,
        [
            {"id": "x", "name": "Film.2020.1080p", "links": [{"url": f"{prefix}1"}]},
            {"id": "y", "name": "Film.2020.720p", "links": [{"url": f"{prefix}2"}]},
        ],
    )
    media = Media(type=MediaType.MOVIE, title="Film", year=2020)
    result = await services.engine.search(
        Profile(), SearchQuery(media=media, media_type=MediaType.MOVIE)
    )
    assert len({g.primary.id for g in result.groups}) == 2
