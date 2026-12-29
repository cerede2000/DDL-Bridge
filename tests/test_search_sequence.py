"""Recette synthétique : requêtes successives, pagination et diagnostics."""

from __future__ import annotations

import asyncio
from collections import Counter
from xml.etree import ElementTree as ET

from conftest import NS, catalog_provider
from ddl_bridge.resolve import schedule
from ddl_bridge.resolve.pipeline import Package
from ddl_bridge.sdk import MediaType, SearchOutcome


def synthetic(ident, name, **extra):
    return {
        "id": ident,
        "name": name,
        "links": [{"url": f"https://hoster.demo.invalid/{ident}"}],
        **extra,
    }


async def request(bridge, **params):
    response = await bridge.client.get("/api", params={"apikey": "nzb-key", **params})
    return response, ET.fromstring(response.content)


async def report(bridge, output="newznab"):
    data = (await bridge.client.get("/diagnostics.json", headers={"X-Api-Key": "admin-key"})).json()
    return data["last_qualification"][output]


async def test_interleaved_same_title_movie_series_and_episode(bridge_factory, tmp_path):
    bridge = await bridge_factory(
        [
            catalog_provider(
                tmp_path,
                [
                    synthetic("film", "Lab.2020.FRENCH.1080p"),
                    synthetic("e1", "Lab.S01E01.FRENCH.1080p"),
                    synthetic("e2", "Lab.S01E02.FRENCH.1080p"),
                    synthetic("e3", "Lab.S02E01.FRENCH.1080p"),
                ],
            )
        ]
    )
    calls = [
        ({"t": "movie", "q": "Lab"}, 1, False, "movie"),
        ({"t": "movie", "q": "Lab"}, 1, True, "movie"),
        ({"t": "tvsearch", "q": "Lab"}, 3, False, "series"),
        ({"t": "tvsearch", "q": "Lab", "season": "1"}, 2, False, "series"),
        ({"t": "tvsearch", "q": "Lab", "season": "1", "ep": "2"}, 1, False, "series"),
        ({"t": "movie", "q": "Lab"}, 1, True, "movie"),
        ({"t": "tvsearch", "q": "Lab"}, 3, True, "series"),
    ]
    for params, count, cached, kind in calls:
        response, root = await request(bridge, **params)
        assert len(root.findall("channel/item")) == count
        assert response.headers["X-DDL-Search-Cached"] == str(cached).lower()
        r = await report(bridge)
        assert r["request_id"] == response.headers["X-DDL-Request-ID"]
        assert r["media_type"] == kind
        assert r["search_cached"] == cached
        assert r["resolution_verdicts"]["catalogue"]["hoster_link"] == count
        assert r["provider_reports"][0]["cached"] == cached
    assert not bridge.services.delivery.list()


async def test_series_title_is_not_parsed_as_release_name(bridge_factory, tmp_path):
    bridge = await bridge_factory(
        [
            catalog_provider(
                tmp_path,
                [
                    synthetic("e1", "Studio.VO.2024.S01E01.1080p", title="Studio VO 2024"),
                    synthetic("e2", "Studio.VO.2024.S01E02.1080p", title="Studio VO 2024"),
                ],
            )
        ]
    )
    assert len(await bridge.items(t="tvsearch", q="Studio VO 2024")) == 2
    roots = await bridge.items(t="tvsearch", q="Studio VO 2024 S01E02", season="1")
    assert len(roots) == 1
    assert "S01E02" in roots[0].findtext("title")
    assert (await bridge.newznab(t="tvsearch", q="Studio VO 2024 S01E02", season="2")).get(
        "code"
    ) == "201"
    assert (await bridge.newznab(t="tvsearch", q="Studio VO 2024", ep="2")).get("code") == "201"


async def test_partial_total_not_inflated_and_cursor_keeps_actual_count(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await bridge_factory(
        [
            catalog_provider(
                tmp_path, [synthetic(str(i), f"Lab.2020.FRENCH.1080p-G{i:03d}") for i in range(60)]
            )
        ]
    )
    inspected, expired = 0, False
    real_walk = schedule.walk

    async def walk(*args, **kwargs):
        nonlocal expired
        expired = False  # chaque demande a son délai
        return await real_walk(*args, **kwargs)

    async def verify(member, states, result, *, fresh=False, offline=False):
        nonlocal inspected, expired
        if not expired:
            inspected += 1
            expired = inspected == 16  # le délai tombe à la seizième vérification
        if expired:
            raise TimeoutError
        result.packages.append(Package(member, "synthetic", []))
        result.verdicts["catalogue"] = Counter(hoster_link=1)
        result.work.add(member.id)

    monkeypatch.setattr(schedule, "walk", walk)
    monkeypatch.setattr(bridge.services.resolver, "verify", verify)
    response, root = await request(bridge, t="movie", q="Lab", limit=20)
    first = [i.findtext("guid") for i in root.findall("channel/item")]
    assert len(first) == 15
    assert root.find(f"channel/{NS}response").get("total") == "60"
    assert response.headers["X-DDL-Qualification-Status"] == "timeout"
    assert response.headers["X-DDL-Total-Exact"] == "false"
    assert response.headers["X-DDL-Next-Offset"] == "15"
    # Compatibilité du curseur d'un client avançant de sa taille de page.
    second_response, second = await request(bridge, t="movie", q="Lab", limit=20, offset=20)
    second_ids = [i.findtext("guid") for i in second.findall("channel/item")]
    assert second.find(f"channel/{NS}response").get("total") == "60"
    assert len(second_ids) == 20
    assert set(first).isdisjoint(second_ids)
    assert second_response.headers["X-DDL-Next-Offset"] == "35"
    assert second.find(f"channel/{NS}response").get("offset") == "15"
    third_response, third = await request(bridge, t="movie", q="Lab", limit=20, offset=35)
    third_ids = [i.findtext("guid") for i in third.findall("channel/item")]
    assert third.find(f"channel/{NS}response").get("total") == "60"
    assert len(third_ids) == 20
    assert len(set(first + second_ids + third_ids)) == 55
    assert third_response.headers["X-DDL-Next-Offset"] == "55"
    _, fourth = await request(bridge, t="movie", q="Lab", limit=20, offset=55)
    fourth_ids = [i.findtext("guid") for i in fourth.findall("channel/item")]
    assert len(fourth_ids) == 5
    assert len(set(first + second_ids + third_ids + fourth_ids)) == 60


async def test_series_timeout_and_negative_cache_do_not_affect_movie(bridge_factory, tmp_path):
    bridge = await bridge_factory(
        [
            catalog_provider(
                tmp_path,
                [
                    synthetic("film", "Lab.2020.FRENCH.1080p"),
                    synthetic("e1", "Lab.S01E01.FRENCH.1080p"),
                ],
                name="source",
            ),
        ],
        search_budget_seconds=0.1,
    )
    provider = bridge.services.registry.get("source").provider
    real = provider.search
    slow = True

    async def search(query):
        if query.media_type == MediaType.SERIES and slow:
            await asyncio.sleep(10)
        return await real(query)

    provider.search = search
    assert len(await bridge.items(t="movie", q="Lab")) == 1
    response, root = await request(bridge, t="tvsearch", q="Lab")
    assert response.headers["X-DDL-Search-Partial"] == "true"
    assert response.headers["X-DDL-Total-Exact"] == "false"
    assert not root.findall("channel/item")
    assert (await report(bridge))["provider_reports"][0]["status"] == "timeout"
    assert len(await bridge.items(t="movie", q="Lab")) == 1
    response, _ = await request(bridge, t="tvsearch", q="Lab")
    assert response.headers["X-DDL-Search-Cached"] == "true"
    assert response.headers["X-DDL-Search-Partial"] == "true"
    # Simule uniquement l'expiration du cache dans la base de test.
    bridge.services.db.execute("UPDATE provider_cache SET expires_at = 0")
    slow = False
    assert len(await bridge.items(t="tvsearch", q="Lab")) == 1


async def test_required_verification_never_becomes_a_candidate(bridge_factory, tmp_path):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [synthetic("e1", "Lab.S01E01.FRENCH.1080p")])]
    )
    provider = bridge.services.registry.get("catalogue").provider
    real = provider.search

    async def protected(query):
        return SearchOutcome(status="verification_required", releases=await real(query))

    provider.search = protected
    for cached in ("false", "true"):
        response, root = await request(bridge, t="tvsearch", q="Lab")
        assert response.headers["X-DDL-Search-Cached"] == cached
        assert response.headers["X-DDL-Search-Partial"] == "true"
        assert not root.findall("channel/item")
        assert (await report(bridge))["provider_reports"][0]["status"] == "verification_required"
    assert not bridge.services.delivery.list()


async def test_output_diagnostics_keep_independent_searches(bridge):
    response, _ = await request(bridge, t="movie", q="Sintel")
    await bridge.streams("tt1748166:1:2", "series")
    nzb, stream = await report(bridge), await report(bridge, "stremio")
    assert nzb["request_id"] == response.headers["X-DDL-Request-ID"]
    assert nzb["media_type"] == "movie"
    assert stream["media_type"] == "series"
    assert stream["season"] == 1 and stream["episode"] == 2
    assert nzb["request_id"] != stream["request_id"]
