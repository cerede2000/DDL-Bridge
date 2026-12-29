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
from ddl_bridge.sdk import Resolution, ResolutionState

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


# -- relecture : miroirs, versions multiples, pages suivantes, échecs ----------


def same_release(source: str, url=None) -> list[dict]:
    """La même release chez deux sources : deux miroirs d'un même groupe."""
    hoster = url or f"https://1fichier.com/?{source}"
    return [entry(source, "Film.2020.FRENCH.1080p.WEB-DL.x264-SAME", hoster, imdb_id="tt1727587")]


@pytest.mark.parametrize("blocked", ["lente", "saine"])
async def test_a_blocked_mirror_does_not_lose_the_healthy_one(
    bridge_factory, tmp_path, monkeypatch, blocked
):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, same_release(n), name=n) for n in ("lente", "saine")]
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", BUDGET)
    provider = bridge.services.registry.instances[blocked].provider

    async def hang(*args):
        await asyncio.sleep(30)

    provider.details = hang
    for _ in range(4):
        titles, _, elapsed = await search(bridge, FILM)
        assert len(titles) == 1 and elapsed < BUDGET + 1


async def test_a_mirror_blocked_after_the_healthy_one_is_bounded(
    bridge_factory, tmp_path, monkeypatch
):
    """Plus personne d'autre n'attend : ce qui est acquis est tout de même rendu."""
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, same_release(n), name=n) for n in ("lente", "saine")]
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", BUDGET)
    order: list = []
    for name in ("lente", "saine"):
        provider = bridge.services.registry.instances[name].provider

        async def first_answers(release, name=name, original=provider.get_links):
            order.append(name)
            if len(order) > 1:  # le second miroir interrogé ne répond pas
                await asyncio.sleep(30)
            return await original(release)

        provider.get_links = first_answers
    titles, _, elapsed = await search(bridge, FILM)
    assert len(order) == 2 and len(titles) == 1 and elapsed < BUDGET + 1


def versions(source: str, resolution: str, count: int) -> list[dict]:
    return [
        entry(
            f"{source}{n}",
            f"Film.2020.FRENCH.{resolution}.WEB-DL.x264-{source.upper()}{n}",
            f"https://1fichier.com/?{source}{n}",
        )
        for n in range(1, count + 1)
    ]


async def many(bridge_factory, tmp_path, monkeypatch, *, slow=5, healthy=1):
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, versions("lente", "2160p", slow), name="lente"),
            catalog_provider(tmp_path, versions("saine", "1080p", healthy), name="saine"),
        ]
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", BUDGET)
    return bridge


@pytest.mark.parametrize("stage", ["details", "resolve"])
async def test_the_share_is_for_the_source_not_for_each_version(
    bridge_factory, tmp_path, monkeypatch, stage
):
    """Cinq versions qui échouent chacune en moins d'une part."""
    bridge = await many(bridge_factory, tmp_path, monkeypatch)
    provider = bridge.services.registry.instances["lente"].provider

    async def fails_slowly(*args):
        # Moins que la part (1 s) ; trois pannes avant pause dépasseraient le délai.
        await asyncio.sleep(0.9 if stage == "details" else 0.45)
        if stage == "details":
            raise OSError("injoignable")
        return Resolution(state=ResolutionState.UNAVAILABLE, detail="erreur_reseau")

    setattr(provider, stage, fails_slowly)
    titles, headers, elapsed = await search(bridge, FILM)
    assert sources(titles) == ["saine1"] and elapsed < BUDGET
    # En parallèle, les cinq verdicts « indisponible » tiennent dans le délai : la
    # liste est alors exacte. Des pannes, elles, ne concluent rien.
    assert headers["x-ddl-total-exact"] == ("false" if stage == "details" else "true")


async def test_a_source_slower_than_half_the_delay_is_not_penalised_for_its_neighbours(
    bridge_factory, tmp_path, monkeypatch
):
    """0.2.2 la coupait à la première recherche (part d'un délai partagé) et ne la
    rendait qu'à la suivante. Elle a maintenant tout le délai dès la première."""
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    provider = bridge.services.registry.instances["lente"].provider
    original = provider.details

    async def slow(release):
        await asyncio.sleep(0.65)  # deux appels : 1,3 s, plus que la moitié de 2 s
        return await original(release)

    provider.details = slow
    titles, headers, _ = await search(bridge, FILM)
    assert sources(titles) == ["lente", "saine"]
    assert headers["x-ddl-total-exact"] == "true"


async def test_later_pages_remember_what_was_not_verified(bridge_factory, tmp_path, monkeypatch):
    bridge = await many(bridge_factory, tmp_path, monkeypatch, slow=1, healthy=3)
    block(bridge, "details", [])
    offset, exact, names = 0, [], []
    for _ in range(3):
        titles, headers, _ = await search(bridge, {**FILM, "limit": "1", "offset": str(offset)})
        names += sources(titles)
        exact.append(headers["x-ddl-total-exact"])
        offset = int(headers.get("x-ddl-next-offset", offset + 1))
    assert sorted(names) == ["saine1", "saine2", "saine3"]
    assert exact == ["false"] * 3


@pytest.mark.parametrize("stage", ["details", "get_links"])
async def test_a_failing_source_is_not_an_empty_one(bridge_factory, tmp_path, monkeypatch, stage):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)

    async def down(release):
        raise OSError("503")

    setattr(bridge.services.registry.instances["lente"].provider, stage, down)
    titles, headers, _ = await search(bridge, FILM)
    assert sources(titles) == ["saine"]
    assert headers["x-ddl-total-exact"] == "false"
    report = bridge.services.last_qualification["newznab"]
    assert report["excluded_candidates"]["source_en_echec"] == 1


async def test_a_grab_still_tries_a_source_paused_for_failures(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    items = await bridge.items(**FILM)
    url = items[0].find("enclosure").get("url")
    resolver = bridge.services.resolver
    resolver._failures["lente"] = (3, time.monotonic() + 30)
    resolver._links.clear()
    bridge.services.db.execute("DELETE FROM resolutions")
    response = await bridge.client.get("/" + url.split("://", 1)[1].split("/", 1)[1])
    assert response.status_code == 200, response.text


async def test_two_blocked_sources_never_hide_the_cached_one(bridge_factory, tmp_path, monkeypatch):
    """La part d'une source ne prend pas ce qu'il faut pour atteindre les suivantes."""
    other = catalog_provider(tmp_path, catalog("autre", "2160p"), name="autre")
    bridge = await build(bridge_factory, tmp_path, monkeypatch, others=[other])

    async def hang(release):
        await asyncio.sleep(30)

    for name in ("lente", "autre"):
        bridge.services.registry.instances[name].provider.get_links = hang
    for _ in range(4):
        titles, _, elapsed = await search(bridge, FILM)
        assert sources(titles) == ["saine"] and elapsed < BUDGET + 1


async def test_a_source_blocking_after_a_version_keeps_room_for_the_others(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await many(bridge_factory, tmp_path, monkeypatch, slow=2, healthy=1)
    provider = bridge.services.registry.instances["lente"].provider
    original = provider.get_links
    assert sorted(sources((await search(bridge, FILM))[0])) == ["lente1", "lente2", "saine1"]
    bridge.services.resolver._links = {
        k: v for k, v in bridge.services.resolver._links.items() if "saine" in v[1][0].url
    }
    bridge.services.db.execute("DELETE FROM resolutions")
    called: list = []

    async def once(release):
        called.append(release)
        if len(called) > 1:  # la seconde version ne répond jamais
            await asyncio.sleep(30)
        await asyncio.sleep(BUDGET / 4)
        return await original(release)

    provider.get_links = once
    titles, _, elapsed = await search(bridge, FILM)
    assert sorted(sources(titles))[-1] == "saine1" and len(titles) == 2
    assert elapsed < BUDGET + 1
