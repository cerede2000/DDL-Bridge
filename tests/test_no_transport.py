"""Le bridge est un indexeur : aucun média ne le traverse, et aucun réglage ne
peut réactiver le cache, le relais ou MediaFlow (docs/ARCHITECTURE.md)."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest
import uvicorn

from ddl_bridge.__main__ import _check
from ddl_bridge.api.app import create_app
from ddl_bridge.config import Settings, load_settings
from ddl_bridge.resolve.stream_offer import playback_headers
from ddl_bridge.testing.debrid_server import KEY
from test_debrid_wiring import SERIES, debrid, one, plugin, settings  # noqa: F401
from test_rdt import catalog_provider

SOURCES = Path(__file__).parents[1] / "src/ddl_bridge"
SECRET = "mot-de-passe-ancien"
OBSOLETE = {
    "STREAM_CACHE_ENABLED": "true",
    "STREAM_CACHE_DIR": "/stream-cache",
    "STREAM_CACHE_MAX_GIB": "40",
    "MEDIAFLOW_URL": "http://mediaflow:8888",
    "MEDIAFLOW_API_PASSWORD": SECRET,
}


def test_old_transport_settings_are_ignored_and_named_without_values(tmp_path):
    found = load_settings({**OBSOLETE, "DATA_DIR": str(tmp_path)})
    assert found.obsolete_settings == tuple(sorted(OBSOLETE))
    assert SECRET not in repr(found) and "mediaflow:8888" not in repr(found)
    assert not [n for n in Settings.model_fields if n.startswith(("stream_cache", "mediaflow"))]
    # Une valeur illisible d'un réglage retiré n'empêche pas de démarrer.
    assert load_settings({"STREAM_CACHE_MAX_GIB": "beaucoup"}).obsolete_settings
    assert load_settings({"STREAM_CACHE_ENABLED": ""}).obsolete_settings == ()


async def test_check_names_the_ignored_settings(tmp_path, capsys):
    values = load_settings(
        {**OBSOLETE, "DATA_DIR": str(tmp_path / "data"), "CONFIG_DIR": str(tmp_path)}
    )
    await _check(values.model_copy(update={"cinemeta_enabled": False}))
    out = capsys.readouterr().out
    assert "STREAM_CACHE_ENABLED" in out and "MEDIAFLOW_URL" in out
    assert SECRET not in out and "mediaflow:8888" not in out


@pytest.mark.parametrize("name", ["ddl_bridge.stream", "ddl_bridge.integrations.mediaflow"])
def test_the_transport_modules_are_gone(name):
    assert importlib.util.find_spec(name) is None


def test_no_response_of_the_bridge_can_carry_a_media_file():
    """Aucune réponse en flux ; la seule lecture de fichier sert la console."""
    streamed, files = [], []
    for path in SOURCES.rglob("*.py"):
        if "testing" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        if "StreamingResponse" in source or ("206" in source and "Content-Range" in source):
            streamed.append(path.relative_to(SOURCES).as_posix())
        if "FileResponse" in source:
            files.append(path.relative_to(SOURCES).as_posix())
    assert streamed == []
    assert files == ["admin/routes.py"]


@pytest.mark.parametrize(
    "headers",
    [
        {"Cookie": "session=1"},
        {"Authorization": "Bearer x"},
        {"X-Api-Key": "x"},
        {"User-Agent": "Lecteur/1.0", "cf-clearance": "x"},
        {"Referer": "https://site.example/page?token=abc"},
        {"Referer": "https://user:pass@site.example/"},
        {"Origin": "https://site.example/chemin"},
        {"User-Agent": "Lecteur\r\nCookie: a=b"},
        {"User-Agent": "x" * 600},
        {"User-Agent": "a", "user-agent": "b"},
    ],
)
def test_a_header_that_must_not_leave_the_bridge_makes_the_source_unavailable(headers):
    assert playback_headers(headers) is None


def test_harmless_headers_are_kept_under_their_usual_names():
    given = {"user-agent": "Lecteur/1.0", "REFERER": "https://site.example/page", "Accept": "*/*"}
    assert playback_headers(given) == {
        "User-Agent": "Lecteur/1.0",
        "Referer": "https://site.example/page",
        "Accept": "*/*",
    }


async def test_one_key_gives_one_account_shared_by_both_uses(
    bridge_factory,
    tmp_path,
    debrid,  # noqa: F811
):
    conf = plugin(tmp_path, one(debrid))
    values = settings(debrid, stream_alldebrid_enabled=True, stream_alldebrid_api_key="cle-test")
    values["debrid_inspection_alldebrid_api_key"] = "cle-test"
    bridge = await bridge_factory([conf], **values)
    services = bridge.services
    assert services.stream.account is services.inspection.account
    assert len(services.debrid_accounts) == 1


async def test_a_reference_from_another_account_is_never_offered_to_the_player(
    bridge_factory,
    tmp_path,
    debrid,  # noqa: F811
):
    conf = plugin(tmp_path, one(debrid))
    values = settings(
        debrid, stream_alldebrid_enabled=True, stream_alldebrid_api_key="autre-cle-synthetique"
    )
    bridge = await bridge_factory([conf], **values)
    assert bridge.services.stream.account is not bridge.services.inspection.account
    assert await bridge.streams(f"{SERIES}:1:1", "series") == []
    assert debrid.calls("/v4/link/unlock") == 0
    excluded = bridge.services.excluded
    assert "reference_d_un_autre_compte" in str(excluded)


async def test_a_stream_only_source_is_never_asked_for_the_download_feed(
    bridge_factory, tmp_path, monkeypatch
):
    provider = catalog_provider(tmp_path, [])
    bridge = await bridge_factory([provider], demo=False)
    (instance,) = bridge.services.registry.instances.values()
    asked: list[int] = []

    async def recent(limit):
        asked.append(limit)
        return []

    monkeypatch.setattr(instance.provider, "recent", recent)
    engine = bridge.services.engine
    for output, expected in (("stream", []), ("download", [100])):
        manifest = instance.manifest.model_copy(
            update={"capabilities": ("search", "links", "recent", output)}
        )
        monkeypatch.setattr(instance, "manifest", manifest)
        assert manifest.outputs == {output}
        bridge.services.db.execute("DELETE FROM kv WHERE key = 'rss'")
        await engine.refresh_recent()
        assert asked == expected


async def run_tool(bridge, ident: str, answers: str) -> str:
    """L'outil Mac contre un bridge réellement servi ; sans trousseau ni VLC."""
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
    tool = Path(__file__).parents[1] / "contrib/mac/DDL-Bridge-Remise.command"
    manifest = f"http://127.0.0.1:{port}/stremio-token-0123456789/manifest.json"
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(tool),
            ident,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={"PATH": "/usr/bin:/bin", "DDL_BRIDGE_MANIFEST": manifest, "no_proxy": "*"},
        )
        output, _ = await asyncio.wait_for(process.communicate(answers.encode()), 60)
    finally:
        server.should_exit = True
        await task
    text = output.decode()
    assert process.returncode == 0, text
    for secret in ("stremio-token", "/play/", "/dl/", "/needs-agent/", "FixturePlayer"):
        assert secret not in text
    return text


async def test_the_mac_tool_reads_a_direct_source_with_its_header(bridge_factory, tmp_path, media):
    entry = {
        "id": "a",
        "name": "Film.2020.FRENCH.1080p.WEB",
        "imdb_id": "tt0000002",
        "links": [
            {
                "url": f"{media}/needs-agent/demo.mp4",
                "headers": {"User-Agent": "FixturePlayer/1.0"},
            }
        ],
    }
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    text = await run_tool(bridge, "tt0000002", "1\nv\n")
    assert "adresse directe, en-têtes User-Agent" in text
    assert "Sonde : HTTP 206" in text and "refus" not in text


async def test_the_mac_tool_follows_the_bridge_to_the_source(
    bridge_factory,
    tmp_path,
    debrid,  # noqa: F811
):
    link = debrid.page("film", ("Film.2020.FRENCH.1080p.WEB.mkv", 3_000_000))
    hoster = debrid.state.pages[link][0]
    entry = {
        "id": "h",
        "name": "Film.2020.FRENCH.1080p.WEB",
        "imdb_id": "tt0000002",
        "links": [{"url": hoster}],
    }
    values = {
        "demo": False,
        "stream_alldebrid_enabled": True,
        "stream_alldebrid_api_key": KEY,
        "alldebrid_api_url": debrid.url,
    }
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])], **values)
    text = await run_tool(bridge, "tt0000002", "1\nv\n")
    assert "débloqué à l'ouverture" in text and "redirection 302" in text
    assert "Sonde : HTTP 206" in text and "ce n'est pas attendu" not in text
