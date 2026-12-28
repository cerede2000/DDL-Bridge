"""Régressions de l'audit externe du commit ca8ce07 (P0-01 à P1-03 et P2).

Chaque test a d'abord été exécuté contre ca8ce07, où il échoue.
"""

from __future__ import annotations

import re
import time
import tomllib
from pathlib import Path

import pytest
import yaml

from conftest import NS, catalog_provider
from ddl_bridge.profiles import Profile
from ddl_bridge.sdk import Media, MediaType, SearchQuery
from test_rdt import grab, only, process, rdt_settings, release

ROOT = Path(__file__).parents[1]
HOSTER = "https://1fichier.com/?"


def entry(ident: str, link: str, name: str = "Film.2020.FRENCH.1080p.WEB-DL-GRP", **extra):
    return {"id": ident, "name": name, "links": [{"url": HOSTER + link}], **extra}


def movie_query(title: str = "Film", year: int = 2020) -> SearchQuery:
    media = Media(type=MediaType.MOVIE, title=title, year=year)
    return SearchQuery(media=media, media_type=MediaType.MOVIE)


def series_query(title: str = "Show") -> SearchQuery:
    media = Media(type=MediaType.SERIES, title=title)
    return SearchQuery(media=media, media_type=MediaType.SERIES)


async def links_by_edition(services, query) -> dict[tuple, list[str]]:
    """Ce que chaque version proposée remettrait à RDT."""
    result = await services.engine.search(Profile(), query)
    found = {}
    for group in result.groups:
        r = group.primary.release
        key = (r.resolution, r.audio_codec, r.languages, r.group, r.season, r.episodes)
        links, _ = await services.links_for(group.primary.id, "default")
        found[key] = sorted(link.removeprefix(HOSTER) for link in links)
    return found


# -- P0-01 : identité des éditions -------------------------------------------

FILM = "Film.2020.FRENCH.1080p.WEB-DL-GRP"
VARIANTS = {
    "qualite": (
        ("Film.2020.FRENCH.1080p.WEB-DL-GRP", {}),
        ("Film.2020.FRENCH.720p.WEB-DL-GRP", {}),
    ),
    "audio": ((FILM, {"audio_codec": "AC3"}), (FILM, {"audio_codec": "TrueHD"})),
    "langue": ((FILM, {"languages": ["VFF"]}), (FILM, {"languages": ["VFQ"]})),
    "groupe": ((FILM, {"group": "AAA"}), (FILM, {"group": "BBB"})),
    "saison": (("Show.S01E01.FRENCH.720p", {}), ("Show.S02E01.FRENCH.720p", {})),
    "episode": (("Show.S01E01.FRENCH.720p", {}), ("Show.S01E02.FRENCH.720p", {})),
}


@pytest.mark.parametrize("variant", VARIANTS)
async def test_editions_sharing_a_reference_keep_their_own_links(bridge_factory, tmp_path, variant):
    (first, extra_a), (second, extra_b) = VARIANTS[variant]
    catalog = catalog_provider(
        tmp_path,
        [entry("page", "A", first, **extra_a), entry("page", "B", second, **extra_b)],
    )
    services = (await bridge_factory([catalog])).services
    query = series_query() if first.startswith("Show") else movie_query()
    found = await links_by_edition(services, query)
    assert sorted(found.values()) == [["A"], ["B"]]


@pytest.mark.parametrize("field", ["audio_codec", "group"])
async def test_same_name_different_audio_or_group_are_not_mirrors(bridge_factory, tmp_path, field):
    first = catalog_provider(tmp_path, [entry("a", "A", **{field: "AC3"})], name="un")
    second = catalog_provider(tmp_path, [entry("b", "B", **{field: "TrueHD"})], name="deux")
    services = (await bridge_factory([first, second])).services
    found = await links_by_edition(services, movie_query())
    assert sorted(found.values()) == [["A"], ["B"]]


async def test_ambiguous_reference_is_refused(bridge_factory, tmp_path):
    catalog = catalog_provider(tmp_path, [entry("page", "A"), entry("page", "B")])
    services = (await bridge_factory([catalog])).services
    result = await services.engine.search(Profile(), movie_query())
    assert result.groups == []


async def test_changed_entry_is_never_substituted(bridge_factory, tmp_path):
    catalog = catalog_provider(tmp_path, [entry("page", "A")])
    services = (await bridge_factory([catalog])).services
    result = await services.engine.search(Profile(), movie_query())
    emitted = result.groups[0].primary.id
    catalog_provider(tmp_path, [entry("page", "B", "Film.2020.FRENCH.720p.WEB-DL-GRP")])
    links, _ = await services.links_for(emitted, "default")
    assert links == []


@pytest.mark.parametrize(
    "filename",
    [
        "Film.2020.FRENCH.720p.WEB-DL-GRP.mkv",  # qualité
        "Film.2020.FRENCH.1080p.WEB-DL-AUTRE.mkv",  # groupe
        "Film.2020.FRENCH.1080p.S01E01.WEB-DL-GRP.mkv",  # un épisode pour un film
    ],
)
async def test_link_contradicting_the_edition_is_refused(bridge_factory, tmp_path, filename):
    item = entry("a", "A")
    item["links"][0]["filename"] = filename
    services = (await bridge_factory([catalog_provider(tmp_path, [item])])).services
    result = await services.engine.search(Profile(), movie_query())
    links, _ = await services.links_for(result.groups[0].primary.id, "default")
    assert links == []


async def test_provider_returning_two_things_under_one_identity(bridge_factory, tmp_path):
    services = (await bridge_factory([catalog_provider(tmp_path, [entry("a", "A")])])).services
    provider = services.registry.get("catalogue").provider
    (original,) = await provider.search(movie_query())

    async def twice(query):
        return [original, original.model_copy(update={"data": {"autre": "fichier"}})]

    provider.search = twice
    result = await services.engine.search(Profile(), movie_query())
    assert result.groups == []


async def test_example_provider_survives_reordered_rows(bridge_factory, tmp_path):
    source = ROOT / "examples" / "providers" / "example_catalog"
    csv = tmp_path / "liste.csv"
    header = "name;url\n"
    a = f"Film.2020.FRENCH.1080p.WEB-DL;{HOSTER}A\n"
    b = f"Film.2020.FRENCH.720p.WEB-DL;{HOSTER}B\n"
    csv.write_text(header + a + b, encoding="utf-8")
    plugin = tmp_path / "config" / "providers" / "example_catalog"
    plugin.mkdir(parents=True)
    for path in source.iterdir():
        if path.is_file():
            (plugin / path.name).write_bytes(path.read_bytes())
    conf = {
        "id": "csv",
        "type": "example_catalog",
        "enabled": True,
        "trusted": True,
        "config": {"path": str(csv)},
    }
    services = (await bridge_factory([conf])).services
    result = await services.engine.search(Profile(), movie_query())
    full_hd = next(g for g in result.groups if g.primary.release.resolution == "1080p")
    csv.write_text(header + b + a, encoding="utf-8")
    links, _ = await services.links_for(full_hd.primary.id, "default")
    assert links in ([], [HOSTER + "A"])


# -- P0-02 : état de la tâche RDT --------------------------------------------

DOUBTS = {
    "erreur": {"error": "Torrent lifetime of 60 minutes reached"},
    "erreur_et_terminee": {"error": "Could not add", "completed": "2026-12-28T00:00:00Z"},
    "terminee_sans_liens": {"completed": "2026-12-28T00:00:00Z"},
    "statut_inattendu": {"statusText": "Unknown status"},
    "statut_absent": {"omit": ["statusText"]},
    "telechargements_absents": {"omit": ["downloads"]},
    "compteur_divergent": {"downloadsCount": 2},
    "erreur_debrideur": {"rdStatus": 99},
    "tache_depuis_fichier": {"isFile": True},
    "categorie_vide": {"category": ""},
    "autre_type": {"type": 1},
}


async def emitted(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [release()])], **rdt_settings(rdt, rdt_poll_seconds=60)
    )
    rdt.add_file(await grab(bridge))
    (task,) = rdt.items.values()
    return bridge, task


@pytest.mark.parametrize("doubt", DOUBTS)
async def test_no_delivery_in_case_of_doubt(bridge_factory, tmp_path, rdt, doubt):
    bridge, task = await emitted(bridge_factory, tmp_path, rdt)
    task.update(DOUBTS[doubt])
    state = await process(bridge)
    assert rdt.link_posts == []
    assert state != "submitted"
    assert only(bridge.services.delivery).detail


async def test_error_raised_while_links_are_checked(bridge_factory, tmp_path, rdt):
    bridge, task = await emitted(bridge_factory, tmp_path, rdt)
    real = bridge.services.delivery.links_for

    async def slow(release_id, profile):
        task["error"] = "Runner error"
        return await real(release_id, profile)

    bridge.services.delivery.links_for = slow
    await process(bridge)
    assert rdt.link_posts == []


async def test_replaced_task_is_not_fed_again(bridge_factory, tmp_path, rdt):
    bridge, task = await emitted(bridge_factory, tmp_path, rdt)
    rdt.post_status = 500  # envoi refusé : la remise reste ouverte
    await process(bridge)
    rdt.post_status = None
    task["torrentId"] = "00000000-0000-0000-0000-00000000ffff"
    state = await process(bridge)
    assert len(rdt.link_posts) == 1
    assert state == "failed"


# -- P1-01 : recherche TMDB --------------------------------------------------


@pytest.mark.parametrize("tmdb_id", [45745, 603692, 1184918])
async def test_tmdb_identifiers(bridge_factory, tmp_path, tmdb_id):
    catalog = catalog_provider(
        tmp_path,
        [
            entry("film", "A", tmdb_id=tmdb_id),
            entry("ep", "B", "Show.S01E02.FRENCH.720p", tmdb_id=tmdb_id),
        ],
    )
    bridge = await bridge_factory([catalog])
    assert [t.split(".")[0] for t in await bridge.titles(t="movie", tmdbid=str(tmdb_id))] == [
        "Film"
    ]
    shows = await bridge.titles(t="tvsearch", tmdbid=str(tmdb_id), season="1", ep="2")
    assert [t.split(".")[0] for t in shows] == ["Show"]
    prefixed = await bridge.titles(t="tvsearch", tmdbid=str(tmdb_id), season="S01", ep="E02")
    assert prefixed == shows


@pytest.mark.parametrize(
    "params",
    [
        {"imdbid": "abc"},
        {"tmdbid": "abc"},
        {"tmdbid": "12a"},
        {"tmdbid": "-5"},
        {"tmdbid": "0"},
        {"tmdbid": "123456789012"},
        {"season": "un"},
        {"season": "1", "ep": "x2"},
    ],
)
async def test_invalid_numbers_are_a_protocol_error(bridge, params):
    for mode in ("movie", "tvsearch"):
        root = await bridge.newznab(t=mode, **params)
        assert (root.tag, root.get("code")) == ("error", "201")


# -- P1-02 : pagination ------------------------------------------------------


def many(count: int, prefix: str = "g", **extra) -> list[dict]:
    return [
        entry(
            f"{prefix}{i}",
            f"{prefix}{i}",
            f"Film.2020.FRENCH.1080p.WEB-{prefix.upper()}{i:03d}",
            imdb_id="tt0000001",
            **extra,
        )
        for i in range(count)
    ]


def dead(count: int) -> list[dict]:
    """Versions dont le seul lien a expiré : écartées à la qualification."""
    items = many(count, "mort")
    for item in items:
        item["links"][0]["expires_at"] = 1.0
    return items


async def page(bridge, offset: int, limit: int = 50) -> tuple[list[str], int]:
    root = await bridge.newznab(t="movie", imdbid="tt0000001", offset=str(offset), limit=str(limit))
    total = root.find(f"channel/{NS}response").get("total")
    return [i.findtext("guid") for i in root.findall("channel/item")], int(total)


async def test_sixty_versions_over_two_pages(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, many(60))])
    first, total = await page(bridge, 0)
    second, last_total = await page(bridge, 50)
    assert (len(first), total) == (50, 60)
    assert (len(second), last_total) == (10, 60)
    assert len(set(first + second)) == 60


async def test_exclusions_do_not_shorten_pages(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, dead(20) + many(60))])
    first, total = await page(bridge, 0)
    second, last_total = await page(bridge, 50)
    assert len(first) == 50 and total >= 60
    assert (len(second), last_total) == (10, 60)


async def test_duplicates_from_two_sources_count_once(bridge_factory, tmp_path):
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, many(60), name="un"),
            catalog_provider(tmp_path, many(60), name="deux"),
        ]
    )
    first, total = await page(bridge, 0)
    second, _ = await page(bridge, 50)
    assert total == 60 and len(set(first + second)) == 60


async def test_partial_page_announces_the_rest_and_stays_bounded(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, dead(200) + many(60))])
    resolver = bridge.services.resolver
    real, asked = resolver.qualify, []

    async def counted(members, states, **kwargs):
        asked.append(members[0].id)
        return await real(members, states, **kwargs)

    resolver.qualify = counted
    pages = []
    for _ in range(6):
        asked.clear()
        ids, total = await page(bridge, 0)
        pages.append((len(ids), total))
        if len(ids) == 50:
            break
    assert pages[0][0] < 50 and pages[0][1] > pages[0][0]  # partiel, suite annoncée
    assert pages[-1][0] == 50  # les verdicts déjà connus ne coûtent plus rien


# -- P1-03 : cache et profils ------------------------------------------------


def two_qualities(tmp_path, name="catalogue"):
    return catalog_provider(
        tmp_path,
        [
            entry("hd", "A", "Film.2020.FRENCH.1080p.WEB", imdb_id="tt0000001"),
            entry("sd", "B", "Film.2020.FRENCH.720p.WEB", imdb_id="tt0000001"),
        ],
        name=name,
    )


def profiles(tmp_path, **default) -> None:
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "profiles.yaml").write_text(
        yaml.safe_dump({"profiles": {"default": default}}), encoding="utf-8"
    )


async def test_tightened_profile_hides_cached_results(bridge_factory, tmp_path):
    catalog = two_qualities(tmp_path)
    before = await bridge_factory([catalog], demo=False)
    assert len(await before.titles(t="movie", imdbid="tt0000001")) == 2
    (old,) = [
        i
        for i in await before.items(t="movie", imdbid="tt0000001")
        if "1080p" in i.findtext("title")
    ]
    result = await before.services.engine.search(Profile(), movie_query())
    hd = next(g.primary.id for g in result.groups if g.primary.release.resolution == "1080p")

    profiles(tmp_path, resolutions=["720p"])
    after = await bridge_factory([catalog])  # redémarrage, même base SQLite
    titles = await after.titles(t="movie", imdbid="tt0000001")
    assert len(titles) == 1 and "720p" in titles[0]
    cached = await after.services.engine.search(after.services.profiles["default"], movie_query())
    assert [g.primary.release.resolution for g in cached.groups] == ["720p"]
    assert (await after.nzb(old)).status_code == 404
    assert (await after.services.links_for(hd, "default"))[0] == []


async def test_provider_removed_from_a_profile(bridge_factory, tmp_path):
    one = catalog_provider(tmp_path, [entry("a", "A", imdb_id="tt0000001")], name="un")
    two = catalog_provider(
        tmp_path,
        [entry("b", "B", "Film.2020.FRENCH.720p.WEB", imdb_id="tt0000001")],
        name="deux",
    )
    before = await bridge_factory([one, two])
    assert len(await before.titles(t="movie", imdbid="tt0000001")) == 2
    profiles(tmp_path, providers=["un"])
    after = await bridge_factory([one, two])
    titles = await after.titles(t="movie", imdbid="tt0000001")
    assert len(titles) == 1 and "1080p" in titles[0]


async def test_reconfigured_provider_does_not_reuse_the_cache(bridge_factory, tmp_path):
    before = await bridge_factory([catalog_provider(tmp_path, [entry("a", "A")], name="un")])
    assert len((await before.services.engine.search(Profile(), movie_query())).groups) == 1
    moved = catalog_provider(tmp_path, [], name="vide")
    moved["id"] = "un"
    after = await bridge_factory([moved])
    assert (await after.services.engine.search(Profile(), movie_query())).groups == []


async def test_old_player_link_follows_the_profile(bridge_factory, tmp_path, media):
    item = entry("a", "A", "Film.2020.FRENCH.1080p.WEB", imdb_id="tt0000001")
    item["links"] = [{"url": f"{media}/media/demo.mp4", "expires_at": time.time() + 3600}]
    catalog = catalog_provider(tmp_path, [item])
    before = await bridge_factory([catalog])
    (stream,) = await before.streams("tt0000001")
    path = stream["url"].removeprefix("http://bridge.test")
    assert (await before.client.get(path)).status_code == 302
    profiles(tmp_path, resolutions=["720p"])
    after = await bridge_factory([catalog])
    assert (await after.client.get(path)).status_code == 404


# -- P2 : distribution -------------------------------------------------------


def test_notices_are_shipped_in_the_image():
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    final = dockerfile.rsplit("\nFROM ", 1)[1]
    for name in ("THIRD_PARTY_NOTICES.md", "LICENSE"):
        assert f"!{name}" in ignore
        assert re.search(rf"^COPY .*{re.escape(name)}", final, re.MULTILINE), name


def test_project_licence_is_stated():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Tous droits réservés" in text
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == "LicenseRef-Proprietary"


def test_every_shipped_dependency_is_listed():
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages = {p["name"]: p for p in lock["package"]}
    wanted, queue = set(), ["ddl-bridge-fr"]
    while queue:
        for dependency in packages[queue.pop()].get("dependencies", []):
            marker = dependency.get("marker", "")
            if "win32" in marker or "Windows" in marker:
                continue  # image Linux
            if dependency["name"] not in wanted:
                wanted.add(dependency["name"])
                queue.append(dependency["name"])
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8").lower()
    assert not [name for name in sorted(wanted) if f"| {name} |" not in notices]
