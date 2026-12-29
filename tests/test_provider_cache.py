"""Lot 1 : cache propre à chaque fournisseur, TTL, clés et invalidation."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from conftest import catalog_provider
from ddl_bridge.profiles import Profile
from ddl_bridge.sdk import Media, MediaType, SearchQuery
from ddl_bridge.search.provider_cache import canonical_query, provider_key


def entry(ident: str, name: str, **extra) -> dict:
    link = {"url": f"https://1fichier.com/?{ident}"}
    return {"id": ident, "name": name, "links": [link], **extra}


def movie(title: str, year: int) -> SearchQuery:
    media = Media(type=MediaType.MOVIE, title=title, year=year)
    return SearchQuery(media=media, media_type=MediaType.MOVIE)


def series(season: int | None = None, episode: int | None = None) -> SearchQuery:
    media = Media(type=MediaType.SERIES, title="Show")
    return SearchQuery(media=media, media_type=MediaType.SERIES, season=season, episode=episode)


def counted(services, name: str, behaviour=None) -> list:
    """Compte les appels à une source ; ``behaviour`` remplace sa réponse."""
    provider = services.registry.get(name).provider
    original, calls = provider.search, []

    async def search(query):
        calls.append(query)
        return await behaviour(query) if behaviour else await original(query)

    provider.search = search
    return calls


async def build(bridge_factory, tmp_path, *catalogs, **settings):
    providers = [
        catalog_provider(tmp_path, releases, name=f"source{index}")
        for index, releases in enumerate(catalogs)
    ]
    return await bridge_factory(providers, **settings)


FILM = entry("f", "Show.2020.1080p.WEB")
EPISODES = [
    entry("e3", "Show.S01E03.720p.WEB"),
    entry("e4", "Show.S01E04.720p.WEB"),
    entry("pack", "Show.S01.1080p.WEB"),
]


async def test_two_profiles_and_concurrent_calls_share_one_provider_call(bridge_factory, tmp_path):
    services = (
        await build(
            bridge_factory,
            tmp_path,
            [entry("vo", "Film.2020.1080p.WEB"), entry("fr", "Film.2020.FRENCH.720p.WEB")],
            [entry("x", "Film.2020.2160p.WEB")],
        )
    ).services
    first, second = counted(services, "source0"), counted(services, "source1")
    query = movie("Film", 2020)
    french = Profile(id="fr", require_french_audio=True)
    everything, filtered, again = await asyncio.gather(
        services.engine.search(Profile(), query),
        services.engine.search(french, query),
        services.engine.search(Profile(), query),
    )
    assert len(first) == len(second) == 1
    assert len(everything.groups) == len(again.groups) == 3
    assert [g.primary.release.name for g in filtered.groups] == ["Film.2020.FRENCH.720p.WEB"]
    report = {r.provider: r for r in filtered.reports}
    assert report["source0"].rejected == {"profil_langue_audio_fr": 1}
    assert report["source0"].found == 2 and report["source0"].kept == 1
    assert report["source1"].status == "filtered"


async def test_failed_source_alone_is_asked_again(bridge_factory, tmp_path):
    services = (
        await build(
            bridge_factory,
            tmp_path,
            [entry("a", "Film.2020.1080p.WEB")],
            [entry("b", "Film.2020.720p.WEB")],
            circuit_failure_threshold=10,
        )
    ).services

    async def broken(query):
        raise RuntimeError("panne")

    healthy, failing = counted(services, "source0"), counted(services, "source1", broken)
    query = movie("Film", 2020)
    result = await services.engine.search(Profile(), query)
    assert result.partial and len(result.groups) == 1
    assert [r.status for r in result.reports] == ["ok", "error"]
    # Seule l'entrée en erreur expire : la source saine n'est pas rappelée.
    services.db.execute("UPDATE provider_cache SET expires_at = 0 WHERE state = 'error'")
    await services.engine.search(Profile(), query)
    assert len(healthy) == 1 and len(failing) == 2


async def test_lifetimes_depend_on_the_outcome(bridge_factory, tmp_path):
    services = (
        await build(
            bridge_factory,
            tmp_path,
            [entry("a", "Film.2020.1080p.WEB")],
            [entry("b", "Autre.2020.720p.WEB")],
            [entry("c", "Film.2020.480p.WEB")],
            cache_ttl_positive=1000,
            cache_ttl_negative=200,
            cache_ttl_partial=30,
            cache_ttl_error=10,
        )
    ).services

    async def broken(query):
        raise RuntimeError("panne")

    counted(services, "source2", broken)
    await services.engine.search(Profile(), movie("Film", 2020))
    rows = services.db.fetchall(
        "SELECT provider, state, expires_at, created_at FROM provider_cache"
    )
    found = {r["provider"]: (r["state"], round(r["expires_at"] - r["created_at"])) for r in rows}
    assert found == {
        "source0": ("positive", 1000),
        "source1": ("empty", 200),
        "source2": ("error", 10),
    }


def test_keys_never_collide_between_kinds_of_search():
    media = Media(type=MediaType.SERIES, title="Show", imdb_id="tt0000001")
    queries = [
        SearchQuery(text="Show"),
        SearchQuery(text="Show", media_type=MediaType.MOVIE),
        SearchQuery(text="Show", media_type=MediaType.SERIES),
        SearchQuery(text="Show", media_type=MediaType.SERIES, season=1),
        SearchQuery(text="Show", media_type=MediaType.SERIES, season=1, episode=3),
        SearchQuery(media=media, media_type=MediaType.SERIES, season=1, episode=3),
        SearchQuery(media=media, media_type=MediaType.SERIES, season=3, episode=1),
    ]
    assert len({json.dumps(canonical_query(q), sort_keys=True) for q in queries}) == len(queries)
    assert [canonical_query(q)["kind"] for q in queries[:5]] == [
        "general",
        "movie",
        "series",
        "season",
        "episode",
    ]
    # Casse, accents et ponctuation ne changent pas la question.
    assert canonical_query(SearchQuery(text="Amélie.Poulain")) == canonical_query(
        SearchQuery(text="amelie poulain")
    )


async def test_episode_numbers_with_a_leading_zero_share_the_cache(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path, [*EPISODES, FILM])
    calls = counted(bridge.services, "source0")
    plain = await bridge.titles(t="tvsearch", q="Show", season="1", ep="3")
    padded = await bridge.titles(t="tvsearch", q="Show", season="01", ep="03")
    written = await bridge.titles(t="tvsearch", q="Show S01E03")
    assert plain == padded == written and len(plain) == 2  # l'épisode et le pack
    assert len(calls) == 1
    season = await bridge.titles(t="tvsearch", q="Show", season="1")
    film = await bridge.titles(t="movie", q="Show")
    general = await bridge.titles(t="search", q="Show")
    assert len(season) == 3 and len(film) == 1 and len(general) == 4
    assert len(calls) == 4
    # Enchaîner films et séries redonne à chaque recherche son propre résultat.
    assert await bridge.titles(t="movie", q="Show") == film
    assert await bridge.titles(t="tvsearch", q="Show", season="1", ep="3") == plain
    assert len(calls) == 4


async def test_key_follows_configuration_version_and_credentials(bridge_factory, tmp_path):
    secret = "jeton-tres-secret-du-compte-1"
    token = tmp_path / "jeton"
    token.write_text(secret)
    provider = {
        "id": "compte",
        "type": "remote_http",
        "enabled": True,
        "private_hosts": ["127.0.0.1"],
        "config": {"url": "http://127.0.0.1:9", "token_file": str(token)},
    }
    services = (await bridge_factory([provider])).services
    query = movie("Film", 2020)
    before = provider_key(services.registry.get("compte"), query)
    token.write_text("jeton-d-un-autre-compte")
    other = (await bridge_factory([provider])).services
    after = provider_key(other.registry.get("compte"), query)
    assert before != after  # deux comptes ne partagent jamais un résultat
    await services.engine.search(Profile(), query)
    stored = [dict(r) for r in services.db.fetchall("SELECT * FROM provider_cache")]
    assert stored and secret not in json.dumps(stored)


async def test_reload_only_drops_the_cache_of_changed_sources(bridge_factory, tmp_path):
    services = (
        await build(
            bridge_factory,
            tmp_path,
            [entry("a", "Film.2020.1080p.WEB")],
        )
    ).services
    config = services.settings.config_dir
    config.mkdir(parents=True, exist_ok=True)
    first = catalog_provider(tmp_path, [entry("b", "Film.2020.720p.WEB")], "second")
    third = catalog_provider(tmp_path, [entry("c", "Film.2020.480p.WEB")], "third")

    def write(*providers):
        (config / "providers.yaml").write_text(json.dumps({"providers": list(providers)}))

    from ddl_bridge.config_reload import snapshot

    write(first, third)
    assert await services.reload_configuration(snapshot(config))
    query = movie("Film", 2020)
    await services.engine.search(Profile(), query)

    def cached():
        return sorted(
            r["provider"] for r in services.db.fetchall("SELECT provider FROM provider_cache")
        )

    assert cached() == ["second", "source0", "third"]
    # Un profil modifié ne vide aucun résultat de fournisseur.
    (config / "profiles.yaml").write_text("profiles: {default: {resolutions: [720p]}}")
    assert await services.reload_configuration(snapshot(config))
    assert cached() == ["second", "source0", "third"]
    assert len((await services.engine.search(services.profiles["default"], query)).groups) == 1
    third["timeout_seconds"] = 7
    write(first, third)
    assert await services.reload_configuration(snapshot(config))
    assert cached() == ["second", "source0"]


async def test_cache_is_bounded(bridge_factory, tmp_path):
    services = (await build(bridge_factory, tmp_path, [FILM], cache_max_entries=10)).services
    for number in range(25):
        await services.engine.search(Profile(), movie(f"Film {number}", 2020))
    assert services.engine.cache.count() == 10


async def test_substituted_release_leaves_the_provider_cache(bridge_factory, tmp_path):
    from ddl_bridge.search.engine import supersede

    services = (await build(bridge_factory, tmp_path, [entry("a", "Film.2020.1080p.WEB")])).services
    result = await services.engine.search(Profile(), movie("Film", 2020))
    assert services.engine.cache.count() == 1
    supersede(services.db, result.groups[0].primary.id)
    assert services.engine.cache.count() == 0


@pytest.mark.parametrize("ttl", [0])
async def test_zero_lifetime_disables_the_cache(bridge_factory, tmp_path, ttl):
    services = (await build(bridge_factory, tmp_path, [FILM], cache_ttl_positive=ttl)).services
    calls = counted(services, "source0")
    for _ in range(2):
        await services.engine.search(Profile(), movie("Show", 2020))
    assert len(calls) == 2 and time.time()
