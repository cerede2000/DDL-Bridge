"""Revue indépendante de la 0.8.0 : un essai par défaut signalé."""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

import pytest

from conftest import catalog_provider, start_server
from ddl_bridge.api import stremio
from ddl_bridge.logging_setup import redact
from ddl_bridge.sdk import Candidate
from ddl_bridge.testing.debrid_server import KEY
from test_capabilities import native
from test_debrid_wiring import SERIES, debrid, one, plugin, search, settings  # noqa: F401
from test_stream import LINK, film, offer, stream_settings
from test_stream import Debrid as HosterDebrid

FILM = "tt0000001"


def entry(ident: str, name: str, *urls: str, imdb: str = FILM, **link) -> dict:
    return {
        "id": ident,
        "name": name,
        "imdb_id": imdb,
        "links": [{"url": url, **link} for url in urls],
    }


async def one_direct(bridge_factory, tmp_path, url, **link):
    data = entry("f", "Film.2020.FRENCH.1080p.WEB.x264-GRP", url, **link)
    return await bridge_factory([catalog_provider(tmp_path, [data])])


@pytest.fixture
async def player(bridge_factory, tmp_path):
    """Un Stream AllDebrid avec un film chez un hébergeur."""
    fake = HosterDebrid()
    provider = catalog_provider(tmp_path, [film()])
    yield await bridge_factory([provider], **stream_settings(fake)), fake
    fake.server.shutdown()
    fake.server.server_close()


def resolving_to(bridge, candidate: Candidate) -> None:
    (instance,) = bridge.services.registry.instances.values()

    async def resolve(release, found):
        return candidate

    instance.provider.resolve = resolve


def database(bridge) -> str:
    return "\n".join(bridge.services.db._conn.iterdump())


async def test_headers_added_by_resolve_reach_the_player(bridge_factory, tmp_path, media):
    bridge = await one_direct(bridge_factory, tmp_path, f"{media}/media/demo.mp4")
    url = f"{media}/needs-agent/demo.mp4"
    resolving_to(bridge, Candidate(url=url, headers={"User-Agent": "FixturePlayer/1.0"}))
    for _ in range(2):  # la seconde réponse vient du cache de vérification
        (stream,) = await bridge.streams(FILM)
        assert stream["url"] == url
        assert stream["behaviorHints"]["proxyHeaders"]["request"] == {
            "User-Agent": "FixturePlayer/1.0"
        }
    assert "FixturePlayer" not in database(bridge)


async def test_a_secret_header_added_by_resolve_is_named_not_lost(bridge_factory, tmp_path, media):
    bridge = await one_direct(bridge_factory, tmp_path, f"{media}/media/demo.mp4")
    url = f"{media}/private/demo.mp4"
    resolving_to(bridge, Candidate(url=url, headers={"Authorization": "Bearer media-secret"}))
    for _ in range(2):
        assert await bridge.streams(FILM) == []
        last = bridge.services.last_qualification["stremio"]
        assert last["excluded_candidates"] == {"entetes_non_transmissibles": 1}
    assert "media-secret" not in database(bridge)


async def test_a_header_kept_across_a_redirect_is_announced(bridge_factory, tmp_path, media):
    class Elsewhere(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"{media}/needs-agent/demo.mp4")
            self.send_header("Content-Length", "0")
            self.end_headers()

    server, origin = start_server(Elsewhere)
    try:
        bridge = await one_direct(
            bridge_factory,
            tmp_path,
            f"{origin}/aller",
            headers={"User-Agent": "FixturePlayer/1.0", "Authorization": "Bearer media-secret"},
        )
        (stream,) = await bridge.streams(FILM)
    finally:
        server.shutdown()
        server.server_close()
    # La destination n'a reçu que l'agent : c'est lui, et lui seul, qu'il faut.
    assert stream["url"] == f"{media}/needs-agent/demo.mp4"
    assert stream["behaviorHints"]["proxyHeaders"]["request"] == {"User-Agent": "FixturePlayer/1.0"}


async def test_a_signed_address_is_never_written_to_the_database(bridge_factory, tmp_path, media):
    url = f"{media}/media/demo.mp4?signature=jeton-a-ne-pas-garder"
    bridge = await one_direct(bridge_factory, tmp_path, url)
    assert await bridge.streams(FILM)
    assert "jeton-a-ne-pas-garder" not in database(bridge)


def test_the_name_in_a_play_address_is_never_logged():
    line = redact("GET /play/YWJj.def/9f8e7dSECRET.mp4 302 4ms")
    assert "SECRET" not in line and "YWJj" not in line and "302" in line


async def test_a_refusal_of_the_stream_account_does_not_stop_download(
    bridge_factory,
    tmp_path,
    debrid,  # noqa: F811
):
    debrid.state.premium = False
    conf = plugin(tmp_path, one(debrid))
    values = settings(debrid, stream_alldebrid_enabled=True, stream_alldebrid_api_key=KEY)
    bridge = await bridge_factory([conf], **values)
    await bridge.services.stream.ensure()
    assert bridge.services.stream.unavailable() == "compte_non_premium"
    assert bridge.services.inspection.account.blocked("inspection") == ""
    assert (await search(bridge)).findall("channel/item")


async def test_a_virtual_link_needs_the_same_account_as_rdt(
    bridge_factory,
    tmp_path,
    debrid,  # noqa: F811
    rdt,
):
    rdt.user_name = "un-autre-compte"
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **settings(debrid, rdt))
    assert (await search(bridge)).findall("channel/item") == []
    assert "compte_debrideur_different" in str(dict(bridge.services.excluded))


async def test_an_unknown_rdt_account_refuses_a_virtual_link_unless_declared(
    bridge_factory,
    tmp_path,
    debrid,  # noqa: F811
    rdt,
):
    rdt.user_name = None
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **settings(debrid, rdt))
    assert (await search(bridge)).findall("channel/item") == []
    assert "compte_debrideur_non_verifie" in str(dict(bridge.services.excluded))


async def test_the_administrator_can_declare_the_account(
    bridge_factory,
    tmp_path,
    debrid,  # noqa: F811
    rdt,
):
    rdt.user_name = None
    values = settings(debrid, rdt, debrid_inspection_same_account_as_rdt=True)
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **values)
    assert (await search(bridge)).findall("channel/item")


async def test_a_file_of_another_episode_is_never_offered(bridge_factory, tmp_path, media):
    data = {
        "id": "s",
        "name": "Serie.Exemple.2025.S01E01E02.FRENCH.1080p.WEB.x264-GRP",
        "imdb_id": SERIES,
        "links": [
            {
                "url": f"{media}/sized/{size}/{opaque}",
                "package": opaque,
                "filename": f"Serie.Exemple.2025.S01E0{number}.mkv",
            }
            for number, opaque, size in ((1, "aaa", 1100), (2, "bbb", 2200))
        ],
    }
    bridge = await bridge_factory([catalog_provider(tmp_path, [data])])
    found = await bridge.streams(f"{SERIES}:1:2", "series")
    assert [s["url"] for s in found] == [f"{media}/sized/2200/bbb"]


async def test_versions_that_give_nothing_do_not_take_the_place_of_a_readable_one(
    bridge_factory, tmp_path, media, monkeypatch
):
    monkeypatch.setattr(stremio, "MAX_GROUPS", 2)
    archives = [
        entry(f"r{n}", f"Film.2020.FRENCH.2160p.WEB.x265-GRP{n}", f"{media}/media/a{n}.rar")
        for n in range(2)
    ]
    readable = entry("m", "Film.2020.FRENCH.720p.WEB.x264-GRP", f"{media}/media/demo.mp4")
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, archives, name="archives"),
            catalog_provider(tmp_path, [readable], name="lisible"),
        ]
    )
    (stream,) = await bridge.streams(FILM)
    assert stream["url"] == f"{media}/media/demo.mp4"
    last = bridge.services.last_qualification["stremio"]
    assert last["excluded_candidates"] == {"archive": 2}


async def test_a_revoked_debrid_address_is_renewed_once(player):
    bridge, fake = player
    url = await offer(bridge)
    first = (await bridge.client.get(url)).headers["location"]
    fake.state.expire(LINK)
    again = await bridge.client.get(url)
    assert again.status_code == 302 and again.headers["location"] != first
    assert fake.calls("/v4/link/unlock") == 2


async def test_a_request_waits_for_the_first_discovery(player):
    bridge, _ = player
    stream = bridge.services.stream
    released = asyncio.Event()
    fetch = stream.public.fetch

    async def slow(provider):
        await released.wait()
        return await fetch(provider)

    await stream.ensure()
    stream.public.fetch = slow
    stream._listing_at, stream._listing, stream._next_refresh = None, type(stream._listing)(), 0.0
    first = asyncio.create_task(stream.ensure())
    await asyncio.sleep(0)
    second = asyncio.create_task(stream.ensure())
    await asyncio.sleep(0.05)
    assert not second.done()
    released.set()
    await asyncio.gather(first, second)
    assert stream.domains


async def test_play_says_why_a_direct_source_cannot_be_handed_over(bridge_factory, tmp_path, media):
    bridge = await one_direct(
        bridge_factory, tmp_path, f"{media}/media/demo.mp4", expires_at=4_000_000_000
    )
    (stream,) = await bridge.streams(FILM)
    path = urlsplit(stream["url"]).path
    assert path.startswith("/play/")
    resolving_to(
        bridge,
        Candidate(
            url=f"{media}/private/demo.mp4", headers={"Authorization": "Bearer media-secret"}
        ),
    )
    bridge.services.resolver.forget_resolutions()
    response = await bridge.client.get(path)
    assert response.headers["x-ddl-stream-error"] == "entetes_non_transmissibles"
    assert 400 <= response.status_code < 600 and "location" not in response.headers


async def test_in_native_mode_the_account_is_read_only_when_a_delivery_needs_it(
    bridge_factory,
    tmp_path,
    debrid,  # noqa: F811
    rdt,
):
    rdt.capabilities = native()
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **settings(debrid, rdt))
    assert (await search(bridge)).findall("channel/item")
    assert "GET /Api/Settings/Profile" in rdt.calls


def test_no_progressive_reader_is_left():
    from ddl_bridge.net.http import SafeHttp

    assert not hasattr(SafeHttp, "stream")
