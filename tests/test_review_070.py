"""Revue indépendante de la 0.7.0 : un essai par défaut signalé."""

from __future__ import annotations

import asyncio
import gzip
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ddl_bridge.net.http import DomainLimiter, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.stream import cache as cache_module
from ddl_bridge.stream.cache import CacheError, Source
from ddl_bridge.stream.serve import Meter, serve
from ddl_bridge.testing.debrid_server import File, content
from test_capabilities import clock, native, service  # noqa: F401
from test_rdt import catalog_provider, rdt_settings, release
from test_stream import LINK, NAME, build, debrid, film, offer  # noqa: F401
from test_stream_cache import (
    MIB,
    SIZE,
    block_cache,
    block_requests,
    cached,  # noqa: F401
    origin,  # noqa: F401
    read,
    renew_never,
)


def current(size: int = SIZE, generation: int = 0) -> str:
    """Le validateur que le faux CDN annonce."""
    return f'"{size}-{generation}"'


def repeated(requests: list[str]) -> list[str]:
    return sorted({r for r in requests if requests.count(r) > 1})


# -- H1 : un bloc qui ne peut pas être gardé n'est pas redemandé sans fin -------


async def test_a_full_disk_does_not_download_the_same_blocks_again(
    origin,  # noqa: F811
    debrid,  # noqa: F811
    tmp_path,
):
    cache = block_cache(tmp_path, min_free=1)
    cache.disk_free = lambda path: 0
    found = await cache.open("film", origin(current()), renew_never)
    reading = cache.read(found, 0, SIZE - 1)
    assert await anext(reading)
    await asyncio.sleep(0.5)  # le lecteur est en pause
    assert not repeated(block_requests(debrid))
    await reading.aclose()
    await cache.close()


async def test_a_disk_refusing_writes_does_not_loop(
    origin,  # noqa: F811
    debrid,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    cache = block_cache(tmp_path)

    def refuse(*args):
        raise PermissionError

    monkeypatch.setattr(cache_module, "_write", refuse)
    found = await cache.open("film", origin(current()), renew_never)
    reading = cache.read(found, 0, SIZE - 1)
    assert await anext(reading)
    await asyncio.sleep(0.5)
    assert not repeated(block_requests(debrid))
    await reading.aclose()
    await cache.close()


@pytest.mark.parametrize("why", ["space", "write"])
def test_the_cache_does_not_start_on_an_unusable_volume(tmp_path, monkeypatch, why):
    extra = {}
    if why == "space":
        extra = {"min_free": 10 * MIB, "disk_free": lambda path: MIB}
    else:
        monkeypatch.setattr(cache_module, "_write", lambda *a: (_ for _ in ()).throw(OSError()))
    assert block_cache(tmp_path, **extra).disabled


# -- H2 : un fichier remplacé à la même adresse ne se mélange pas ----------------


@pytest.mark.parametrize("size", [SIZE, SIZE + MIB])
async def test_a_file_replaced_at_the_same_address_is_not_mixed(
    origin,  # noqa: F811
    debrid,  # noqa: F811
    tmp_path,
    size,
):
    cache = block_cache(tmp_path)
    before = origin(current())
    found = await cache.open("film", before, renew_never)
    await read(cache, found, 0, 99)
    await asyncio.sleep(0.3)
    debrid.state.files[LINK] = File(size=size, generation=1)
    after = Source(before.url, size, before.http, current(size, 1))
    found = await cache.open("film", after, renew_never)
    assert await read(cache, found, 0, size - 1) == content(f"{NAME}#1", 0, size - 1)
    await cache.close()


async def test_a_change_noticed_while_reading_stops_and_forgets(
    origin,  # noqa: F811
    debrid,  # noqa: F811
    tmp_path,
):
    cache = block_cache(tmp_path, readahead_seconds=0)
    stale = origin(current())
    renewals = []

    async def renew() -> Source:
        renewals.append(1)
        return Source(stale.url, SIZE, stale.http, current(generation=1))

    found = await cache.open("film", stale, renew)
    await read(cache, found, 0, 99)
    await asyncio.sleep(0.3)
    debrid.state.files[LINK] = File(size=SIZE, generation=1)
    with pytest.raises(CacheError, match="fichier_modifie"):
        await read(cache, found, 4 * MIB, 5 * MIB - 1)
    assert renewals and not found.blocks and cache.status()["used_bytes"] == 0
    await cache.close()


# -- M1, M4, M6 : invalidation, annulation, balayage -----------------------------


async def test_a_block_written_late_is_not_adopted_after_a_restart(
    origin,  # noqa: F811
    debrid,  # noqa: F811
    tmp_path,
):
    cache = block_cache(tmp_path, readahead_seconds=0)
    found = await cache.open("film", origin(current()), renew_never)
    await read(cache, found, 0, 4 * MIB - 1)
    await asyncio.sleep(0.3)
    old = sorted(found.path.glob("*.blk"))[-1]
    name, data = old.name, old.read_bytes()
    debrid.state.files[LINK] = File(size=SIZE, generation=1)
    found = await cache.open("film", origin(current(generation=1)), renew_never)
    await read(cache, found, 0, 99)
    await asyncio.sleep(0.3)
    kept = cache.status()["blocks"]
    await cache.close()
    (found.path / name).write_bytes(data)  # l'écriture qui traînait se termine
    again = block_cache(tmp_path)
    assert again.status()["blocks"] == kept and not (found.path / name).exists()
    await again.close()


async def test_a_reader_is_not_left_waiting_for_a_cancelled_block(
    origin,  # noqa: F811
    debrid,  # noqa: F811
    tmp_path,
):
    cache = block_cache(tmp_path)
    found = await cache.open("film", origin(current()), renew_never)
    reading = cache.read(found, 0, 99)
    waiting = asyncio.create_task(anext(reading))
    await asyncio.sleep(0)  # le téléchargement est créé, pas encore commencé
    debrid.state.files[LINK] = File(size=SIZE + MIB, generation=1)
    before = found.source
    other = Source(before.url + "?autre", SIZE + MIB, before.http, '"n"')
    await cache.open("film", other, renew_never)
    with pytest.raises(CacheError):
        await asyncio.wait_for(waiting, 2)
    await reading.aclose()
    await cache.close()


async def test_a_sweep_during_the_identity_check_keeps_the_accounts(
    origin,  # noqa: F811
    debrid,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    now = [1000.0]
    cache = block_cache(tmp_path, clock=lambda: now[0])
    found = await cache.open("film", origin(""), renew_never)
    await read(cache, found, 0, 99)
    await asyncio.sleep(0.3)
    check = cache._same_file

    async def slow(*args):
        now[0] += 120
        cache.sweep()
        return await check(*args)

    monkeypatch.setattr(cache, "_same_file", slow)
    debrid.state.expire(LINK)
    found = await cache.open("film", origin(""), renew_never)
    status = cache.status()
    assert status["files"] == 1 and status["used_bytes"] >= 0
    assert cache.files[found.key] is found
    assert status["used_bytes"] == found.cached_bytes
    await cache.close()


# -- M8, L1, L3 : répertoire et réponses inattendues -----------------------------


def test_only_directories_written_by_the_cache_are_removed(tmp_path):
    stranger = tmp_path / "blocks" / ("a" * 40)  # la forme d'une empreinte de torrent
    stranger.mkdir(parents=True)
    (stranger / "film.mkv").write_bytes(b"precieux")
    block_cache(tmp_path)
    assert (stranger / "film.mkv").read_bytes() == b"precieux"


def test_a_file_that_cannot_be_removed_does_not_stop_the_start(tmp_path, monkeypatch):
    left = tmp_path / "blocks" / ("b" * 40)
    left.mkdir(parents=True)
    (left / "meta.json").write_text('{"size": 100, "block": 1048576, "validator": "", "used": 1}')
    (left / "0.part").write_bytes(b"x")

    def refuse(self, *args, **kwargs):
        raise PermissionError

    monkeypatch.setattr(Path, "unlink", refuse)
    cache = block_cache(tmp_path)
    assert cache.status()["blocks"] == 0


async def test_an_encoded_answer_is_not_cached(tmp_path):
    body = b"a" * MIB

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            packed = gzip.compress(body)
            self.send_response(206)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Range", f"bytes 0-{MIB - 1}/{MIB}")
            self.send_header("Content-Length", str(len(packed)))
            self.end_headers()
            self.wfile.write(packed)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    http = SafeHttp(HostPolicy(None, frozenset({"127.0.0.1"})), DomainLimiter(8))
    cache = block_cache(tmp_path)
    try:
        url = f"http://127.0.0.1:{server.server_port}/f"
        found = await cache.open("film", Source(url, MIB, http, ""), renew_never)
        with pytest.raises(CacheError):
            await read(cache, found, 0, 99)
        assert cache.status()["used_bytes"] == 0
    finally:
        await cache.close()
        await http.close()
        server.shutdown()
        server.server_close()


# -- M5 : le type annoncé par la source n'est pas repris tel quel ----------------


@pytest.mark.parametrize("announced", ["text/html", "image/svg+xml", "application/xhtml+xml"])
async def test_the_cache_never_serves_an_active_type(origin, tmp_path, announced):  # noqa: F811
    cache = block_cache(tmp_path)
    found = await cache.open("film", origin(current()), renew_never)
    answer = await serve(
        cache,
        found,
        Meter(),
        head=True,
        range_header=None,
        if_range=None,
        content_type=announced,
    )
    assert answer.media_type == "video/x-matroska"
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in answer.headers["content-security-policy"]
    await cache.close()


# -- M7 : un déblocage lent ne retient pas le rechargement de la configuration ---


async def test_a_slow_unlock_does_not_hold_the_configuration(build, monkeypatch):  # noqa: F811
    bridge = await build()
    url = await offer(bridge)
    release_it, started = asyncio.Event(), asyncio.Event()
    unlock = bridge.services.stream.unlock

    async def slow(link):
        started.set()
        await release_it.wait()
        return await unlock(link)

    monkeypatch.setattr(bridge.services.stream, "unlock", slow)
    playing = asyncio.create_task(bridge.client.get(url))
    await asyncio.wait_for(started.wait(), 5)

    async def reload():
        async with bridge.services.configuration.write():
            pass

    await asyncio.wait_for(reload(), 2)
    release_it.set()
    assert (await playing).status_code == 302


# -- L2 : un profil retiré pendant la lecture l'arrête ----------------------------


async def test_a_removed_profile_stops_the_reading(cached, debrid, monkeypatch):  # noqa: F811
    from ddl_bridge.api import stremio

    bridge, url = await cached()
    seen = []
    original = stremio.serve_cached

    async def spy(*args, **kwargs):
        seen.append(kwargs["alive"])
        return await original(*args, **kwargs)

    monkeypatch.setattr(stremio, "serve_cached", spy)
    assert (await bridge.client.get(url, headers={"Range": "bytes=0-9"})).status_code == 206
    (alive,) = seen
    assert alive()
    monkeypatch.setattr(bridge.services, "profiles", {})
    assert not alive()


# -- M2 : une source de lecture seule ne fournit rien à RDT -----------------------


async def test_a_stream_only_source_never_feeds_rdt(bridge_factory, tmp_path, rdt):
    name = "Film.2020.FRENCH.1080p.WEB-DL-GRP"
    dead = release(name=name, links=[{"url": "https://hebergeur-inconnu.invalid/f"}])
    lent = release(name=name, links=[{"url": "https://rapidgator.net/file/abc/Film.mkv"}])
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, [dead], name="telechargement"),
            catalog_provider(tmp_path, [lent], name="lecture"),
        ],
        **rdt_settings(rdt),
    )
    instance = bridge.services.registry.instances["lecture"]
    instance.manifest = instance.manifest.model_copy(
        update={"capabilities": frozenset({"search", "links", "stream"})}
    )
    await bridge.streams("tt0000001")  # la release de lecture est connue
    ids = [
        row["id"]
        for row in bridge.services.db.fetchall(
            "SELECT id FROM releases WHERE provider = 'telechargement'"
        )
    ]
    (ident,) = ids
    stored = bridge.services.engine.load(ident)
    profile = bridge.services.profiles.get("default")
    members = bridge.services.siblings(stored, profile)
    assert [m.release.provider for m in members] == ["telechargement"]
    links, _ = await bridge.services.links_for(ident, "default")
    assert links == []


# -- M3 : un autre débrideur ne garde pas les hébergeurs de l'ancien --------------


async def test_native_listing_failure_drops_the_previous_debrid(service, rdt):  # noqa: F811
    rdt.capabilities = native()
    assert (await service.refresh()).provider == "alldebrid"
    rdt.capabilities = native(provider="TorBox", status="discovery_unsupported", hosters=[])
    rdt.replies["/v1/api/webdl/hosters"] = (500, b"panne", {})
    found = await service.refresh()
    assert found.provider == "torbox" and not found.domains


async def test_without_a_validator_the_same_address_is_checked_again(
    origin,  # noqa: F811
    debrid,  # noqa: F811
    tmp_path,
):
    now = [1000.0]
    cache = block_cache(tmp_path, clock=lambda: now[0], idle_ttl=3600)
    found = await cache.open("film", origin(""), renew_never)
    await read(cache, found, 0, 99)
    await asyncio.sleep(0.3)
    debrid.state.files[LINK] = File(size=SIZE, generation=1)
    now[0] += 601
    found = await cache.open("film", origin(""), renew_never)
    assert cache.status()["invalidations"] == 1
    assert await read(cache, found, 0, 99) == content(f"{NAME}#1", 0, 99)
    await cache.close()
