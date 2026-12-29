"""Moteur de recherche : vérification, déduplication, cache, sources lentes."""

from __future__ import annotations

import asyncio

from conftest import catalog_provider
from ddl_bridge.profiles import Profile
from ddl_bridge.sdk import Media, MediaType, SearchQuery


def entry(ident: str, name: str, **extra) -> dict:
    link = {"url": f"https://1fichier.com/?{ident}"}
    return {"id": ident, "name": name, "links": [link], **extra}


def movie(title: str, year: int) -> SearchQuery:
    media = Media(type=MediaType.MOVIE, title=title, year=year)
    return SearchQuery(media=media, media_type=MediaType.MOVIE)


def episode(title: str, season: int, number: int) -> SearchQuery:
    media = Media(type=MediaType.SERIES, title=title)
    return SearchQuery(media=media, media_type=MediaType.SERIES, season=season, episode=number)


def names(result) -> list[str]:
    return sorted(g.primary.release.name for g in result.groups)


async def build(bridge_factory, tmp_path, *catalogs, **settings):
    providers = [
        catalog_provider(tmp_path, releases, name=f"source{index}")
        for index, releases in enumerate(catalogs)
    ]
    return (await bridge_factory(providers, **settings)).services


async def test_homonyms_need_the_right_year(bridge_factory, tmp_path):
    services = await build(
        bridge_factory,
        tmp_path,
        [
            entry("a", "Dune.1984.1080p.BluRay"),
            entry("b", "Dune.2021.1080p.BluRay"),
            entry("c", "Dune.1080p.WEB"),  # année inconnue : film non confirmé
            entry("d", "Dune.Part.Two.2024.1080p.WEB"),
        ],
    )
    result = await services.engine.search(Profile(), movie("Dune", 2021))
    assert names(result) == ["Dune.2021.1080p.BluRay"]


async def test_specials_multi_episodes_and_packs(bridge_factory, tmp_path):
    services = await build(
        bridge_factory,
        tmp_path,
        [
            entry("s0", "Show.S00E02.720p.WEB"),
            entry("multi", "Show.S01E01E02.720p.WEB"),
            entry("pack", "Show.S01.1080p.WEB"),
            entry("other", "Show.S02E02.720p.WEB"),
        ],
    )
    profile = Profile()
    assert names(await services.engine.search(profile, episode("Show", 0, 2))) == [
        "Show.S00E02.720p.WEB"
    ]
    assert names(await services.engine.search(profile, episode("Show", 1, 2))) == [
        "Show.S01.1080p.WEB",
        "Show.S01E01E02.720p.WEB",
    ]


async def test_same_edition_from_two_sources_is_one_version(bridge_factory, tmp_path):
    name = "Film.2020.FRENCH.1080p.WEB-DL.x264-GRP"
    services = await build(bridge_factory, tmp_path, [entry("a", name)], [entry("z", name)])
    result = await services.engine.search(Profile(), movie("Film", 2020))
    assert len(result.groups) == 1
    assert len(result.groups[0].members) == 2


async def test_two_versions_of_one_page_stay_distinct(bridge_factory, tmp_path):
    services = await build(
        bridge_factory,
        tmp_path,
        [
            entry("page", "Film.2020.FRENCH.1080p.WEB"),
            entry("page", "Film.2020.FRENCH.720p.WEB"),
        ],
    )
    result = await services.engine.search(Profile(), movie("Film", 2020))
    assert len({g.primary.id for g in result.groups}) == 2


async def test_slow_source_gives_partial_results(bridge_factory, tmp_path):
    services = await build(
        bridge_factory,
        tmp_path,
        [entry("a", "Film.2020.FRENCH.1080p.WEB")],
        [entry("b", "Film.2020.FRENCH.720p.WEB")],
        search_budget_seconds=0.3,
    )

    async def slow(query):
        await asyncio.sleep(5)
        return []

    services.registry.get("source1").provider.search = slow
    result = await services.engine.search(Profile(), movie("Film", 2020))
    assert result.partial
    assert names(result) == ["Film.2020.FRENCH.1080p.WEB"]
    assert {r.provider: r.error for r in result.reports}["source1"] == "delai_depasse"


async def test_cache_is_shared_between_profiles_and_covers_empty_results(bridge_factory, tmp_path):
    services = await build(
        bridge_factory,
        tmp_path,
        [entry("vo", "Film.2020.1080p.WEB"), entry("fr", "Film.2020.FRENCH.720p.WEB")],
    )
    provider = services.registry.get("source0").provider
    original, calls = provider.search, []

    async def counted(query):
        calls.append(query)
        return await original(query)

    provider.search = counted
    french = Profile(id="fr", require_french_audio=True)
    query = movie("Film", 2020)
    assert len((await services.engine.search(Profile(), query)).groups) == 2
    assert names(await services.engine.search(french, query)) == ["Film.2020.FRENCH.720p.WEB"]
    assert (await services.engine.search(french, query)).cached
    assert len(calls) == 1  # une question, un appel, quel que soit le profil
    absent = movie("Absent", 1999)
    assert (await services.engine.search(Profile(), absent)).groups == []
    assert (await services.engine.search(Profile(), absent)).cached
    assert len(calls) == 2


async def test_concurrent_identical_searches_ask_once(bridge_factory, tmp_path):
    services = await build(bridge_factory, tmp_path, [entry("a", "Film.2020.1080p.WEB")])
    provider = services.registry.get("source0").provider
    calls = []

    async def counted(query):
        calls.append(query)
        await asyncio.sleep(0.05)
        return []

    provider.search = counted
    query = movie("Film", 2020)
    await asyncio.gather(*(services.engine.search(Profile(), query) for _ in range(5)))
    assert len(calls) == 1


async def test_cached_partial_search_keeps_report_and_short_ttl(bridge_factory, tmp_path):
    services = await build(
        bridge_factory,
        tmp_path,
        [entry("a", "Film.2020.1080p.WEB")],
        [entry("b", "Film.2020.720p.WEB")],
        search_budget_seconds=0.05,
        cache_ttl_partial=3,
    )
    calls = []

    async def slow(query):
        calls.append(query)
        await asyncio.sleep(10)
        return []

    services.registry.get("source1").provider.search = slow
    q = movie("Film", 2020)
    fresh = await services.engine.search(Profile(), q)
    cached = await services.engine.search(Profile(), q)
    assert fresh.partial and cached.partial and cached.cached
    assert names(fresh) == names(cached) == ["Film.2020.1080p.WEB"]
    assert len(calls) == 1
    assert cached.reports[1].status == "timeout"
    assert cached.reports[1].cached
    assert services.engine.last_reports["source1"].cached
    row = services.db.fetchone("SELECT expires_at FROM provider_cache WHERE provider = 'source1'")
    import time

    assert row and 0 < row["expires_at"] - time.time() <= 3


async def test_explicit_partial_metadata_and_verification_outcomes(bridge_factory, tmp_path):
    from ddl_bridge.sdk import SearchOutcome

    services = await build(
        bridge_factory,
        tmp_path,
        [entry("a", "Film.2020.1080p.WEB")],
        [entry("b", "Film.2020.720p.WEB")],
    )
    partial_provider = services.registry.get("source0").provider
    blocked_provider = services.registry.get("source1").provider
    original_partial = partial_provider.search
    original_blocked = blocked_provider.search

    async def partial(query):
        return SearchOutcome(status="partial", releases=await original_partial(query))

    async def blocked(query):
        # Même si une source renvoie par erreur des éditions avec ce statut,
        # aucune ne doit entrer dans l'index.
        return SearchOutcome(status="verification_required", releases=await original_blocked(query))

    partial_provider.search = partial
    blocked_provider.search = blocked
    result = await services.engine.search(Profile(), movie("Film", 2020))
    assert result.partial and names(result) == ["Film.2020.1080p.WEB"]
    assert [r.status for r in result.reports] == ["partial", "verification_required"]
    assert services.db.fetchone("SELECT 1 FROM releases WHERE provider = 'source1'") is None


async def test_search_diagnostics_empty_and_filtered(bridge_factory, tmp_path):
    services = await build(bridge_factory, tmp_path, [entry("a", "Film.2020.1080p.WEB")])
    result = await services.engine.search(
        Profile(id="fr", require_french_audio=True), movie("Film", 2020)
    )
    assert result.reports[0].status == "filtered"
    result = await services.engine.search(Profile(), movie("Absent", 2020))
    assert result.reports[0].status == "empty"


def test_search_report_migration_preserves_existing_data(tmp_path):
    import sqlite3
    import time

    from ddl_bridge.db.database import MIGRATIONS, Database

    path = tmp_path / "v4.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY)")
        for script in sorted(MIGRATIONS.glob("*.sql"))[:4]:
            conn.executescript(script.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations VALUES (?)", (int(script.name[:4]),))
        conn.execute(
            "INSERT INTO search_cache VALUES ('default', 'old', '[]', ?)", (time.time() + 100,)
        )
        conn.execute("INSERT INTO kv VALUES ('keep', 'value', NULL)")
        conn.execute(
            "INSERT INTO resolutions VALUES ('edition', 'link', '{}', ?)", (time.time() + 100,)
        )
        conn.execute(
            "INSERT INTO deliveries (post_url, profile, release_id, title, state, "
            "next_attempt_at, deadline_at, created_at, updated_at) "
            "VALUES ('post', 'default', 'edition', 't', 'submitted', 0, 0, 0, 0)"
        )
    db = Database(path)
    try:
        assert db.fetchone("SELECT 1 FROM search_cache") is None
        assert db.fetchone("SELECT value FROM kv WHERE key = 'keep'")["value"] == "value"
        assert db.fetchone("SELECT 1 FROM resolutions WHERE release_id = 'edition'")
        assert (
            db.fetchone("SELECT state FROM deliveries WHERE post_url = 'post'")["state"]
            == "submitted"
        )
        assert db.fetchone("SELECT 1 FROM schema_migrations WHERE version = 5")
    finally:
        db.close()
