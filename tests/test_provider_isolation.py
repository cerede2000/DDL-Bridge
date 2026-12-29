"""0.2.2 : une source bloquée pendant la vérification ne prive pas les autres.

Deux fournisseurs synthétiques : « lente », classée devant (2160p), et « saine »
(1080p). La lente se bloque à une étape choisie de la vérification.
"""

from __future__ import annotations

import asyncio
import time
from http.server import BaseHTTPRequestHandler
from xml.etree import ElementTree as ET

import pytest

from conftest import catalog_provider, start_server
from ddl_bridge.resolve import pipeline

BUDGET = 2.0
FILM = {"t": "movie", "q": "Film"}
SERIES = {"t": "tvsearch", "q": "Serie", "season": "1", "ep": "3"}
STAGES = ["details", "get_links", "resolve", "http"]


@pytest.fixture
def stuck():
    """Un serveur qui accepte la requête et ne répond pas avant longtemps."""
    released = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            deadline = time.monotonic() + 20
            while not released and time.monotonic() < deadline:
                time.sleep(0.05)
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server, url = start_server(Handler)
    server.daemon_threads = True
    yield url
    released.append(True)
    server.shutdown()
    server.server_close()


def entry(ident: str, name: str, url: str, **extra) -> dict:
    return {"id": ident, "name": name, "links": [{"url": url}], **extra}


def catalog(source: str, resolution: str, url=None) -> list[dict]:
    hoster = url or f"https://1fichier.com/?{source}"
    return [
        entry(
            f"{source}-film",
            f"Film.2020.FRENCH.{resolution}.WEB-DL.x264-{source.upper()}",
            f"{hoster}film",
        ),
        entry(
            f"{source}-serie",
            f"Serie.S01E03.FRENCH.{resolution}.WEB-DL.x264-{source.upper()}",
            f"{hoster}serie",
        ),
    ]


async def build(bridge_factory, tmp_path, monkeypatch, *, slow_url=None, budget=BUDGET, others=()):
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, catalog("lente", "2160p", slow_url), name="lente"),
            catalog_provider(tmp_path, catalog("saine", "1080p"), name="saine"),
            *others,
        ]
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", budget)
    return bridge


def block(bridge, stage: str, entered: list) -> callable:
    """Bloque « lente » à l'étape voulue ; rend ce qui la rétablit."""
    provider = bridge.services.registry.instances["lente"].provider
    if stage == "http":  # c'est le lien lui-même qui ne répond pas
        return lambda: None
    original = getattr(provider, stage)

    async def hang(*args):
        entered.append(stage)
        await asyncio.sleep(30)

    setattr(provider, stage, hang)
    return lambda: setattr(provider, stage, original)


async def search(bridge, params) -> tuple[list[str], dict, float]:
    started = time.monotonic()
    response = await bridge.client.get("/api", params={"apikey": "nzb-key", **params})
    elapsed = time.monotonic() - started
    items = ET.fromstring(response.content).findall("channel/item")
    return [i.findtext("title") for i in items], dict(response.headers), elapsed


def sources(titles: list[str]) -> list[str]:
    return [t.rsplit("-", 1)[1].split()[0].lower() for t in titles]


def left_over() -> list:
    """Les tâches de vérification encore en cours : il ne doit pas en rester."""
    return [
        t
        for t in asyncio.all_tasks()
        if "qualify" in repr(t.get_coro()) and t is not asyncio.current_task()
    ]


@pytest.mark.parametrize("stage", STAGES)
async def test_a_blocked_source_does_not_hide_the_healthy_one(
    bridge_factory, tmp_path, monkeypatch, stuck, stage
):
    slow_url = f"{stuck}/page/" if stage == "http" else None
    bridge = await build(bridge_factory, tmp_path, monkeypatch, slow_url=slow_url)
    block(bridge, stage, [])
    for _ in range(4):
        titles, headers, elapsed = await search(bridge, FILM)
        assert sources(titles) == ["saine"]
        assert headers["x-ddl-qualification-status"] == "complete"
        assert headers["x-ddl-total-exact"] == "false"  # la lente n'est pas vérifiée
        assert elapsed < BUDGET + 1
    assert not left_over()
    # Trois dépassements : elle n'est plus appelée, et ne coûte plus rien.
    assert bridge.services.resolver.paused("lente")
    assert elapsed < BUDGET / 2
    report = bridge.services.last_qualification["newznab"]
    assert report["sources_stalled"] == ["lente"]
    assert report["excluded_candidates"]["source_lente"] == 1


async def test_a_merely_slow_source_within_its_share_is_kept(bridge_factory, tmp_path, monkeypatch):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    provider = bridge.services.registry.instances["lente"].provider
    original = provider.details

    async def slow(release):
        await asyncio.sleep(0.2)
        return await original(release)

    provider.details = slow
    titles, headers, _ = await search(bridge, FILM)
    assert sources(titles) == ["lente", "saine"]
    assert headers["x-ddl-total-exact"] == "true"
    assert not bridge.services.resolver.paused("lente")


async def test_a_source_alone_keeps_the_whole_delay(bridge_factory, tmp_path, monkeypatch):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, catalog("lente", "2160p"), name="lente")]
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", 1.0)
    provider = bridge.services.registry.instances["lente"].provider
    original = provider.details

    async def slow(release):
        await asyncio.sleep(0.35)  # deux appels : plus que la moitié du délai
        return await original(release)

    provider.details = slow
    titles, _, _ = await search(bridge, FILM)
    assert sources(titles) == ["lente"]


async def test_two_blocked_sources_leave_a_share_to_the_third(
    bridge_factory, tmp_path, monkeypatch
):
    other = catalog_provider(tmp_path, catalog("autre", "2160p"), name="autre")
    bridge = await build(bridge_factory, tmp_path, monkeypatch, budget=3.0, others=[other])

    async def hang(release):
        await asyncio.sleep(30)

    for name in ("lente", "autre"):
        bridge.services.registry.instances[name].provider.get_links = hang
    titles, _, elapsed = await search(bridge, FILM)
    assert sources(titles) == ["saine"] and elapsed < 3.0


async def test_simultaneous_searches(bridge_factory, tmp_path, monkeypatch):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    block(bridge, "resolve", [])
    answers = await asyncio.gather(*(search(bridge, FILM) for _ in range(6)))
    assert [sources(titles) for titles, _, _ in answers] == [["saine"]] * 6
    assert all(elapsed < BUDGET + 2 for _, _, elapsed in answers)
    assert not left_over()


@pytest.mark.parametrize("first, second", [(FILM, SERIES), (SERIES, FILM)])
@pytest.mark.parametrize("stage", ["details", "resolve"])
async def test_film_and_series_one_after_the_other(
    bridge_factory, tmp_path, monkeypatch, stage, first, second
):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    block(bridge, stage, [])
    for params in (first, second, first):
        titles, _, elapsed = await search(bridge, params)
        assert sources(titles) == ["saine"] and elapsed < BUDGET + 1


@pytest.mark.parametrize("stage", ["details", "get_links", "resolve"])
async def test_a_recovered_source_comes_back(bridge_factory, tmp_path, monkeypatch, stage):
    monkeypatch.setattr(pipeline, "PAUSE_SECONDS", 0.4)
    bridge = await build(bridge_factory, tmp_path, monkeypatch, budget=0.8)
    entered: list = []
    restore = block(bridge, stage, entered)
    for _ in range(3):
        await search(bridge, FILM)
    calls = len(entered)
    await search(bridge, FILM)
    assert len(entered) == calls  # en pause : plus appelée
    restore()
    await asyncio.sleep(0.5)
    titles, headers, _ = await search(bridge, FILM)
    assert sources(titles) == ["lente", "saine"]
    assert headers["x-ddl-total-exact"] == "true"
    assert "lente" not in bridge.services.resolver._stalls


async def test_known_verdicts_of_a_paused_source_are_still_served(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    titles, _, _ = await search(bridge, FILM)
    assert sources(titles) == ["lente", "saine"]
    for _ in range(3):
        bridge.services.resolver.stalled("lente")
    block(bridge, "details", entered := [])
    titles, _, _ = await search(bridge, FILM)
    assert sources(titles) == ["lente", "saine"] and not entered


async def test_the_console_reset_lifts_the_pause(bridge_factory, tmp_path, monkeypatch):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    for _ in range(3):
        bridge.services.resolver.stalled("lente")
    response = await bridge.client.post(
        "/admin/api/providers/lente/reset",
        json={"confirm": True},
        headers={"X-Api-Key": "admin-key"},
    )
    assert response.status_code == 200
    assert not bridge.services.resolver.paused("lente")


@pytest.mark.parametrize("stage", ["details", "resolve", "http"])
async def test_stremio_serves_the_healthy_source(
    bridge_factory, tmp_path, monkeypatch, media, stuck, stage
):
    def film(source: str, resolution: str, url: str) -> list[dict]:
        name = f"Film.2020.FRENCH.{resolution}.WEB-DL.x264-{source.upper()}"
        return [entry(source, name, url, imdb_id="tt1727587")]

    slow_url = f"{stuck}/x.mp4" if stage == "http" else f"{media}/media/lente.mp4"
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, film("lente", "2160p", slow_url), name="lente"),
            catalog_provider(
                tmp_path, film("saine", "1080p", f"{media}/media/saine.mp4"), name="saine"
            ),
        ]
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", BUDGET)
    block(bridge, stage, [])
    for _ in range(2):
        response = await bridge.client.get("/stremio-token-0123456789/stream/movie/tt1727587.json")
        names = [s["name"] for s in response.json()["streams"]]
        assert len(names) == 1 and "1080p" in names[0]
        assert response.headers["Cache-Control"] == "no-store"
