"""Audit post-0.2.0 : les limites d'un profil ne comptent que les versions remettables."""

from __future__ import annotations

from xml.etree import ElementTree as ET

from conftest import NS, catalog_provider
from ddl_bridge.config_reload import snapshot

FILM = "Film"


def release(ident: str, resolution: str, alive: bool, *, media: str, **extra) -> dict:
    """Vivante : lien d'hébergeur. Morte : page qui répond 404."""
    url = f"https://1fichier.com/?{ident}" if alive else f"{media}/absent/{ident}"
    name = f"Film.2020.FRENCH.{resolution}.WEB-DL.x264-{ident.upper()}"
    return {"id": ident, "name": name, "links": [{"url": url}], **extra}


def profiles(bridge, body: str) -> None:
    directory = bridge.services.settings.config_dir
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "profiles.yaml").write_text(f"profiles:\n  arr: {body}\n", encoding="utf-8")


async def limited(bridge, body: str) -> None:
    profiles(bridge, body)
    assert await bridge.services.reload_configuration(snapshot(bridge.services.settings.config_dir))


async def page(bridge, **params) -> tuple[list[str], int, dict]:
    params = {"apikey": "nzb-key", "t": "movie", "q": FILM, **params}
    response = await bridge.client.get("/api", params=params)
    root = ET.fromstring(response.content)
    guids = [item.findtext("guid") for item in root.findall("channel/item")]
    total = int(root.find(f"channel/{NS}response").get("total"))
    return guids, total, dict(response.headers)


async def walk(bridge, limit: int, **params) -> list[str]:
    """Toutes les pages, comme le ferait un client qui suit l'en-tête de suite."""
    seen: list[str] = []
    offset = 0
    for _ in range(50):
        guids, total, headers = await page(bridge, limit=limit, offset=offset, **params)
        seen += guids
        assert total >= len(seen)
        if "x-ddl-next-offset" not in headers:
            assert total == len(seen)
            return seen
        offset = int(headers["x-ddl-next-offset"])
    raise AssertionError("pagination sans fin")


def names(bridge, guids: list[str]) -> list[str]:
    return [bridge.services.engine.load(g.removeprefix("ddlb-")).release.name for g in guids]


async def test_a_dead_edition_leaves_its_place(bridge_factory, tmp_path, media):
    catalog = [
        release("a", "2160p", False, media=media),
        release("b", "1080p", True, media=media),
    ]
    bridge = await bridge_factory([catalog_provider(tmp_path, catalog)])
    every, total, _ = await page(bridge)
    assert len(every) == total == 1
    await limited(bridge, "{max_results: 1}")
    guids, total, headers = await page(bridge)
    assert guids == every and total == 1 and headers["x-ddl-total-exact"] == "true"


async def test_limits_over_a_run_of_dead_editions(bridge_factory, tmp_path, media):
    # 30 éditions de 2160p à 1080p : les 6 premières mortes, puis une sur deux.
    catalog = [
        release(f"e{n:02d}", "2160p" if n < 12 else "1080p", n >= 6 and n % 2 == 0, media=media)
        for n in range(30)
    ]
    bridge = await bridge_factory([catalog_provider(tmp_path, catalog)])
    every = await walk(bridge, 100)
    assert len(every) == 12
    for wanted, expected in ((1, 1), (5, 5), (20, 12)):
        await limited(bridge, f"{{max_results: {wanted}}}")
        guids, total, _ = await page(bridge)
        assert guids == every[:expected] and total == expected, wanted
        for size in (1, 2, 3):
            assert await walk(bridge, size) == every[:expected], (wanted, size)
    await limited(bridge, "{max_per_resolution: 2}")
    best = names(bridge, every)
    wanted_names = [n for n in best if "2160p" in n][:2] + [n for n in best if "1080p" in n][:2]
    for size in (1, 3, 100):
        assert names(bridge, await walk(bridge, size)) == wanted_names, size
    await limited(bridge, "{max_per_resolution: 2, max_results: 3}")
    assert names(bridge, await walk(bridge, 2)) == wanted_names[:3]


async def test_limits_resume_after_an_exhausted_budget(bridge_factory, tmp_path, media):
    catalog = [release(f"d{n:02d}", "1080p", n % 5 == 4, media=media) for n in range(25)]
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, catalog)], max_qualify=1, qualify_budget_seconds=30
    )
    await limited(bridge, "{max_results: 3}")
    seen: list[str] = []
    offset = 0
    exhausted = False
    for _ in range(30):
        guids, total, headers = await page(bridge, limit=2, offset=offset)
        exhausted |= headers["x-ddl-qualification-status"] == "budget_exhausted"
        seen += guids
        if "x-ddl-next-offset" not in headers:
            break
        assert int(headers["x-ddl-next-offset"]) > offset
        offset = int(headers["x-ddl-next-offset"])
    assert exhausted and len(seen) == len(set(seen)) == 3


async def test_cached_verdicts_cost_nothing_and_nothing_alive_is_empty(
    bridge_factory, tmp_path, media
):
    catalog = [release(f"d{n}", "1080p", False, media=media) for n in range(6)]
    bridge = await bridge_factory([catalog_provider(tmp_path, catalog)])
    await limited(bridge, "{max_results: 1}")
    for _ in range(2):
        guids, total, headers = await page(bridge)
        assert guids == [] and total == 0 and headers["x-ddl-total-exact"] == "true"
    report = bridge.services.last_qualification["newznab"]
    assert report["fresh_groups"] == 0 and report["groups_examined"] == 6


async def test_limits_across_providers(bridge_factory, tmp_path, media):
    first = [release("a", "2160p", False, media=media), release("b", "1080p", True, media=media)]
    second = [release("c", "2160p", True, media=media), release("d", "720p", True, media=media)]
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, first, name="un"),
            catalog_provider(tmp_path, second, name="deux"),
        ]
    )
    every = await walk(bridge, 100)
    await limited(bridge, "{max_results: 2}")
    assert await walk(bridge, 1) == every[:2]


async def test_a_season_counts_episode_by_episode_and_the_feed_is_not_limited(
    bridge_factory, tmp_path, media
):
    def episode(number: int, group: str, alive: bool) -> dict:
        ident = f"e{number}{group}"
        url = f"https://1fichier.com/?{ident}" if alive else f"{media}/absent/{ident}"
        name = f"Lab.S01E0{number}.FRENCH.1080p.WEB-DL-{group.upper()}"
        return {"id": ident, "name": name, "links": [{"url": url}]}

    catalog = [
        episode(n, group, not (n == 1 and group == "a"))
        for n in (1, 2, 3)
        for group in ("a", "b", "c")
    ]
    bridge = await bridge_factory([catalog_provider(tmp_path, catalog)])
    await limited(bridge, "{max_results: 1}")
    season = names(bridge, await walk(bridge, 2, t="tvsearch", q="Lab", season="1"))
    assert [n.split(".")[1] for n in season] == ["S01E01", "S01E02", "S01E03"]
    one = await walk(bridge, 100, t="tvsearch", q="Lab", season="1", ep="1")
    assert len(one) == 1
    # Sans critère : le flux des nouveautés.
    feed, total, _ = await page(bridge, t="search", q="", limit=100)
    assert len(feed) > 1 and total >= len(feed)


async def test_stremio_and_diagnostic_skip_dead_editions(bridge_factory, tmp_path, media):
    def direct(ident: str, name: str, url: str) -> dict:
        link = {"url": url, "filename": f"{ident}.mp4"}
        identity = {"title": "Sintel", "imdb_id": "tt1727587"}
        return {"id": ident, "name": name, "links": [link], **identity}

    catalog = [
        direct("a", "Sintel.2010.FRENCH.2160p.WEB-DL.x264-A", f"{media}/absent/a.mp4"),
        direct("b", "Sintel.2010.FRENCH.1080p.WEB-DL.x264-B", f"{media}/media/b.mp4"),
    ]
    bridge = await bridge_factory([catalog_provider(tmp_path, catalog)])
    directory = bridge.services.settings.config_dir
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "profiles.yaml").write_text(
        "profiles:\n  default: {max_results: 1}\n  arr: {max_results: 1}\n", encoding="utf-8"
    )
    assert await bridge.services.reload_configuration(snapshot(directory))
    (stream,) = await bridge.streams("tt1727587")
    assert "1080p" in stream["name"]
    found = (
        await bridge.client.post(
            "/admin/api/search",
            json={"kind": "movie", "query": "Sintel", "qualify": 5},
            headers={"X-Api-Key": "admin-key"},
        )
    ).json()
    assert [g["qualification"]["status"] for g in found["groups"]] == ["inutilisable", "utilisable"]
    assert found["groups_over_limit"] == 0
