"""Cache disque : plages HTTP, réutilisation, concurrence, pannes et reprise."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest
import uvicorn

from ddl_bridge.api.app import create_app
from ddl_bridge.net.http import DomainLimiter, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.stream.cache import BlockCache, CacheError, Source
from ddl_bridge.stream.serve import Unsatisfiable, requested_range
from ddl_bridge.testing.debrid_server import File, content
from test_stream import LINK, NAME, build, debrid, film, offer  # noqa: F401

MIB = 1024**2
SIZE = 8 * MIB + 12345


def expected(start: int, end: int, name: str = NAME) -> bytes:
    return content(name, start, end)


def cache_settings(tmp_path, **extra):
    return {
        "stream_cache_enabled": True,
        "stream_cache_dir": tmp_path / "stream-cache",
        "stream_cache_block_mib": 1,
        "stream_cache_min_free_gib": 0,
        **extra,
    }


@pytest.fixture
def cached(build, debrid, tmp_path):  # noqa: F811
    debrid.state.files[LINK] = File(size=SIZE)

    async def start(**settings):
        bridge = await build(**cache_settings(tmp_path, **settings))
        return bridge, await offer(bridge)

    return start


async def fetch(bridge, url, value=None, **headers):
    if value:
        headers["Range"] = value
    return await bridge.client.get(url, headers=headers)


def block_requests(debrid) -> list[str]:  # noqa: F811
    return [value for _, _, value in debrid.files() if value != "bytes=0-0"]


@pytest.mark.parametrize(
    ("header", "found"),
    [
        (None, None),
        ("bytes=0-99", (0, 99)),
        ("bytes=100-", (100, 999)),
        ("bytes=-100", (900, 999)),
        ("bytes=-5000", (0, 999)),
        ("bytes=990-2000", (990, 999)),
        ("bytes=5-4", None),
        ("items=0-1", None),
        ("bytes=abc", None),
    ],
)
def test_requested_range(header, found):
    assert requested_range(header, 1000) == found


@pytest.mark.parametrize("header", ["bytes=1000-", "bytes=-0", "bytes=0-1,5-9"])
def test_unsatisfiable_ranges(header):
    with pytest.raises(Unsatisfiable):
        requested_range(header, 1000)


async def test_ranges_and_bytes_are_exact(cached, debrid):  # noqa: F811
    bridge, url = await cached()
    head = await bridge.client.head(url)
    assert "content-length" not in head.headers  # rien n'est débloqué pour un HEAD
    first = await fetch(bridge, url, "bytes=0-99")
    assert first.status_code == 206 and first.content == expected(0, 99)
    assert first.headers["content-range"] == f"bytes 0-99/{SIZE}"
    assert first.headers["x-ddl-stream-cache"] == "on"
    head = await bridge.client.head(url)
    assert head.status_code == 200 and int(head.headers["content-length"]) == SIZE
    tail = await fetch(bridge, url, "bytes=-10")
    assert tail.content == expected(SIZE - 10, SIZE - 1)
    across = await fetch(bridge, url, f"bytes={MIB - 7}-{2 * MIB + 6}")
    assert across.content == expected(MIB - 7, 2 * MIB + 6)
    beyond = await fetch(bridge, url, f"bytes={SIZE}-")
    assert beyond.status_code == 416
    assert beyond.headers["content-range"] == f"bytes */{SIZE}"
    stale = await bridge.client.get(url, headers={"Range": "bytes=0-9", "If-Range": '"x"'})
    assert stale.status_code == 200 and len(stale.content) == SIZE
    same = await bridge.client.get(
        url, headers={"Range": "bytes=0-9", "If-Range": first.headers["etag"]}
    )
    assert same.status_code == 206


async def test_a_second_read_of_the_same_place_comes_from_the_cache(cached, debrid):  # noqa: F811
    bridge, url = await cached()
    at = lambda share: f"bytes={int(SIZE * share)}-{int(SIZE * share) + 500_000}"  # noqa: E731
    for share in (0.0, 0.8, 0.25):
        response = await fetch(bridge, url, at(share))
        assert response.content == expected(int(SIZE * share), int(SIZE * share) + 500_000)
    await asyncio.sleep(0.2)  # lectures d'avance terminées ou abandonnées
    served, asked = debrid.state.served, len(debrid.files())
    again = await fetch(bridge, url, at(0.8))
    assert again.content == expected(int(SIZE * 0.8), int(SIZE * 0.8) + 500_000)
    assert (debrid.state.served, len(debrid.files())) == (served, asked)
    status = bridge.services.cache.status()
    assert status["cache_bytes"] >= 500_000 and status["stored_blocks"] >= 3
    assert status["active_readers"] == 0


async def test_two_readers_share_one_upstream_read_per_block(cached, debrid):  # noqa: F811
    bridge, url = await cached()
    whole = await asyncio.gather(fetch(bridge, url), fetch(bridge, url))
    assert [r.content == expected(0, SIZE - 1) for r in whole] == [True, True]
    asked = block_requests(debrid)
    assert len(asked) == len(set(asked)) == 9  # huit blocs d'un Mio et le reste
    assert debrid.calls("/v4/link/unlock") == 1


async def test_an_expired_address_is_renewed_during_playback(cached, debrid):  # noqa: F811
    bridge, url = await cached()
    assert (await fetch(bridge, url, "bytes=0-99")).status_code == 206
    await asyncio.sleep(0.2)
    debrid.state.expire(LINK)
    later = await fetch(bridge, url, f"bytes={5 * MIB}-{5 * MIB + 99}")
    assert later.content == expected(5 * MIB, 5 * MIB + 99)
    assert bridge.services.cache.status()["renewals"] == 1
    assert debrid.calls("/v4/link/unlock") == 2


async def test_a_different_file_behind_a_new_address_is_never_mixed(cached, debrid):  # noqa: F811
    bridge, url = await cached()
    assert (await fetch(bridge, url, "bytes=0-99")).status_code == 206
    await asyncio.sleep(0.2)
    debrid.state.expire(LINK)
    debrid.state.files[LINK] = File(size=SIZE, generation=1)  # même taille, autre contenu
    refused = await fetch(bridge, url, f"bytes={5 * MIB}-{5 * MIB + 99}")
    assert refused.status_code == 409
    assert refused.headers["x-ddl-stream-error"] == "fichier_modifie"
    status = bridge.services.cache.status()
    assert status["invalidations"] == 1
    fresh = await fetch(bridge, url, "bytes=0-99")
    assert fresh.content == expected(0, 99, f"{NAME}#1")


async def test_a_full_cache_evicts_the_oldest_blocks(cached, debrid):  # noqa: F811
    bridge, url = await cached(stream_cache_max_gib=3 / 1024)  # trois blocs
    whole = await fetch(bridge, url)
    assert whole.content == expected(0, SIZE - 1)
    await asyncio.sleep(0.2)
    status = bridge.services.cache.status()
    assert status["used_bytes"] <= 3 * MIB and status["evictions"] >= 5
    on_disk = sum(p.stat().st_size for p in bridge.services.cache.directory.rglob("*.blk"))
    assert on_disk == status["used_bytes"]


async def test_a_nearly_full_disk_passes_the_bytes_without_keeping_them(cached, debrid):  # noqa: F811
    bridge, url = await cached(stream_cache_min_free_gib=1)
    bridge.services.cache.disk_free = lambda path: 100 * MIB
    response = await fetch(bridge, url, f"bytes=0-{2 * MIB}")
    assert response.content == expected(0, 2 * MIB)
    status = bridge.services.cache.status()
    assert status["used_bytes"] == 0 and status["not_stored"] >= 2


async def test_a_revoked_token_stops_the_reading(cached, debrid):  # noqa: F811
    bridge, url = await cached()
    assert (await fetch(bridge, url, "bytes=0-99")).status_code == 206
    bridge.services.tokens.db.execute("UPDATE tokens SET revoked_at = 1")
    assert (await fetch(bridge, url, "bytes=0-99")).status_code == 404


async def test_a_source_ignoring_ranges_is_not_downloaded_whole(cached, debrid):  # noqa: F811
    debrid.state.files[LINK] = File(size=SIZE, ranges=False)
    bridge = None
    debrid.state.files[LINK].size = SIZE
    bridge, url = await cached()
    response = await fetch(bridge, url, f"bytes={5 * MIB}-")
    assert response.status_code == 302 and response.headers["x-ddl-stream-cache"] == "bypass"
    assert bridge.services.cache.status()["used_bytes"] == 0


async def test_the_console_reports_without_any_address(cached, debrid):  # noqa: F811
    bridge, url = await cached()
    assert (await fetch(bridge, url, "bytes=0-99")).status_code == 206
    view = await bridge.client.get("/admin/api/stream", headers={"X-Api-Key": "admin-key"})
    shown = view.json()
    assert shown["alldebrid"]["enabled"] and shown["alldebrid"]["unlocks"] == 1
    assert shown["cache"]["upstream_bytes"] >= 100 and shown["player"]["responses"] == 1
    assert shown["sources"][0]["outputs"] == ["download", "stream"]
    for secret in ("rapidgator", "/dl/", "cle-stream", "compte-secret", "127.0.0.1"):
        assert secret not in view.text
    anonymous = await bridge.client.get("/admin/api/stream")
    assert anonymous.status_code == 401


async def test_direct_http_sources_are_read_through_the_cache(build, debrid, media, tmp_path):  # noqa: F811
    bridge = await build([film([{"url": f"{media}/media/{NAME}"}])], **cache_settings(tmp_path))
    url = await offer(bridge)
    head = await bridge.client.head(url)
    assert head.status_code == 200 and int(head.headers["content-length"]) > 0
    part = await fetch(bridge, url, "bytes=10-19")
    assert part.status_code == 206 and len(part.content) == 10
    again = await fetch(bridge, url, "bytes=10-19")
    assert again.content == part.content
    assert bridge.services.cache.status()["cache_bytes"] >= 10


# -- le cache seul ------------------------------------------------------------


@pytest.fixture
async def origin(debrid):  # noqa: F811
    debrid.state.files[LINK] = File(size=SIZE)
    http = SafeHttp(HostPolicy(None, frozenset({"127.0.0.1"})), DomainLimiter(8))

    def source(validator: str = f'"{SIZE}-0"') -> Source:  # l'ETag du faux CDN
        token = debrid.state.token(LINK)
        return Source(f"{debrid.url}/dl/{token}/{NAME}", SIZE, http, validator)

    yield source
    await http.close()


def block_cache(tmp_path, **extra) -> BlockCache:
    values = {
        "max_bytes": 64 * MIB,
        "session_bytes": 64 * MIB,
        "block": MIB,
        "readahead_seconds": 90,
        "min_free": 0,
        "idle_ttl": 60,
        **extra,
    }
    cache = BlockCache(tmp_path / "blocks", **values)
    cache.start()
    return cache


async def renew_never():
    raise CacheError("lien_expire")


async def read(cache, found, start, end) -> bytes:
    return b"".join([piece async for piece in cache.read(found, start, end)])


async def test_complete_blocks_survive_a_restart_and_partial_ones_do_not(origin, tmp_path):
    cache = block_cache(tmp_path)
    found = await cache.open("film", origin(), renew_never)
    await read(cache, found, 0, 3 * MIB - 1)
    await asyncio.sleep(0.2)
    await cache.close()
    kept = sorted(p.name for p in found.path.glob("*.blk"))
    assert len(kept) >= 3
    (found.path / "7.part").write_bytes(b"coupure")
    (found.path / kept[-1]).write_bytes(b"tronque")
    stranger = cache.directory / "ne-pas-toucher"
    stranger.mkdir()

    again = block_cache(tmp_path)
    assert again.status()["blocks"] == len(kept) - 1
    assert not list(found.path.glob("*.part")) and not (found.path / kept[-1]).exists()
    assert stranger.is_dir()  # rien d'autre que ses propres répertoires
    reopened = await again.open("film", origin(), renew_never)
    assert await read(again, reopened, 0, 99) == expected(0, 99)
    assert again.status()["upstream_bytes"] == 0
    await again.close()


async def test_without_a_validator_a_sample_decides(origin, debrid, tmp_path):  # noqa: F811
    cache = block_cache(tmp_path)
    found = await cache.open("film", origin(""), renew_never)
    await read(cache, found, 0, 99)
    await asyncio.sleep(0.2)
    debrid.state.expire(LINK)
    await cache.open("film", origin(""), renew_never)  # nouvelle adresse, même contenu
    assert cache.status()["invalidations"] == 0 and found.blocks
    debrid.state.expire(LINK)
    debrid.state.files[LINK] = File(size=SIZE, generation=1)
    await cache.open("film", origin(""), renew_never)
    assert cache.status()["invalidations"] == 1 and not found.blocks
    await cache.close()


async def test_idle_files_are_removed(origin, tmp_path):
    now = [1000.0]
    cache = block_cache(tmp_path, clock=lambda: now[0])
    found = await cache.open("film", origin(), renew_never)
    await read(cache, found, 0, 99)
    await asyncio.sleep(0.2)
    cache.sweep()
    assert found.path.is_dir()
    now[0] += 61
    cache.sweep()
    assert not found.path.exists() and cache.status()["used_bytes"] == 0
    await cache.close()


async def test_leaving_early_abandons_the_read_ahead(origin, debrid, tmp_path):  # noqa: F811
    cache = block_cache(tmp_path)
    found = await cache.open("film", origin(), renew_never)
    reading = cache.read(found, 0, SIZE - 1)
    assert await anext(reading)
    await reading.aclose()
    await asyncio.sleep(0.3)
    status = cache.status()
    assert status["active_readers"] == 0 and status["pending_blocks"] == 0
    assert len(block_requests(debrid)) <= 4  # pas le fichier entier
    await cache.close()


async def test_the_mac_tool_measures_through_the_bridge(cached, debrid):  # noqa: F811
    """L'outil Mac, contre un bridge réellement servi ; sans trousseau ni VLC."""
    bridge, _ = await cached()
    server = uvicorn.Server(
        uvicorn.Config(create_app(bridge.services), port=0, log_level="warning", lifespan="off")
    )
    task = asyncio.create_task(server.serve())
    for _ in range(500):
        if server.started:
            break
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    bridge.services.settings.public_url = f"http://127.0.0.1:{port}"
    tool = Path(__file__).parent.parent / "contrib" / "mac" / "DDL-Bridge-4K-Test.command"
    env = {
        "PATH": "/usr/bin:/bin",
        "DDL_BRIDGE_MANIFEST": f"http://127.0.0.1:{port}/stremio-token-0123456789/manifest.json",
        "DDL_BRIDGE_ADMIN_KEY": "admin-key",
    }
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(tool),
            "tt0000001",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        output, _ = await asyncio.wait_for(process.communicate(b"1\nm\n"), 60)
    finally:
        server.should_exit = True
        await task
    text = output.decode()
    assert process.returncode == 0, text
    assert "AllDebrid à la demande" in text and "à 80 % (bis)" in text
    assert "diffèrent" not in text and "inattendu" not in text
    for secret in ("stremio-token", "admin-key", "/play/", "/dl/"):
        assert secret not in text


async def test_the_player_rate_can_be_capped(cached, debrid):  # noqa: F811
    bridge, url = await cached(stream_cache_max_mbps=80)  # 10 Mo/s
    began = time.monotonic()
    response = await bridge.client.get(url, headers={"Range": "bytes=0-4194303"})
    assert response.status_code == 206 and len(response.content) == 4194304
    assert time.monotonic() - began >= 0.3
