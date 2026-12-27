"""Réglages, secrets, journaux, lecture signée et MediaFlow."""

from __future__ import annotations

import json
import logging
import time
from base64 import urlsafe_b64encode
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit

import pytest

from conftest import catalog_provider, start_server
from ddl_bridge.config import load_settings
from ddl_bridge.logging_setup import RedactingFormatter, redact
from ddl_bridge.security import Signer, ensure_secret


def test_secrets_from_files(tmp_path):
    secret = tmp_path / "key"
    secret.write_text("depuis-un-fichier\n")
    settings = load_settings(
        {
            "NEWZNAB_API_KEY_FILE": str(secret),
            "RDT_SUPPORTED_HOSTERS": " 1fichier.com , rapidgator.net ",
            "METADATA_CINEMETA_ENABLED": "false",
            "PUBLIC_URL": "https://exemple.test/ddl/",
        }
    )
    assert settings.newznab_api_key == "depuis-un-fichier"
    assert settings.rdt_supported_hosters == ("1fichier.com", "rapidgator.net")
    assert not settings.cinemeta_enabled
    assert settings.path_prefix == "/ddl"


@pytest.mark.parametrize("value", ["ftp://x", "http://user:pw@x/", "http://x/?a=1", "pas-une-url"])
def test_invalid_urls_are_refused(value):
    with pytest.raises(ValueError):
        load_settings({"INTERNAL_URL": value})


def test_secrets_are_generated_once_and_private(tmp_path):
    first = ensure_secret(tmp_path, "k", "")
    assert len(first) >= 32
    assert ensure_secret(tmp_path, "k", "") == first
    assert (tmp_path / "secrets" / "k").stat().st_mode & 0o777 == 0o600


def test_signature_is_bound_to_purpose():
    signer = Signer("secret")
    signature = signer.sign("nzb", "a")
    assert signer.verify(signature, "nzb", "a")
    assert not signer.verify(signature, "play", "a")
    assert not Signer("autre").verify(signature, "nzb", "a")


@pytest.mark.parametrize(
    "line",
    [
        "GET /api?t=search&apikey=SECRET123",
        "GET /SECRETTOKEN0123456789/manifest.json",
        "GET /SECRETTOKEN0123456789/stream/movie/tt1.json",
        "GET /play/SECRETOPAQUE.sig/film.mp4",
        "Authorization: Bearer SECRET123",
        "http://cdn.test/f.mkv?token=SECRET123",
        "password=SECRET123",
        '{"apikey": "SECRET123"}',
        "Cookie: SID=SECRET123",
    ],
)
def test_redaction(line):
    cleaned = redact(line)
    assert "SECRET" not in cleaned


def test_formatter_redacts_arguments():
    record = logging.LogRecord("x", 20, "f", 1, "url %s", ("http://a.test/?k=SECRET",), None)
    assert "SECRET" not in RedactingFormatter("%(message)s").format(record)


async def test_play_link_redirects_and_rejects_tampering(bridge_factory, tmp_path, media):
    entry = {
        "id": "f",
        "name": "Film.2020.FRENCH.1080p.WEB",
        "imdb_id": "tt0000001",
        "links": [{"url": f"{media}/media/demo.mp4", "expires_at": time.time() + 3600}],
    }
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    [stream] = await bridge.streams("tt0000001")
    path = urlsplit(stream["url"]).path
    assert path.startswith("/play/")
    response = await bridge.client.get(path)
    assert response.status_code == 302
    assert response.headers["location"] == f"{media}/media/demo.mp4"
    assert response.content == b""
    head, _, name = path.rpartition("/")
    assert (await bridge.client.get(f"{head}x/{name}")).status_code == 404
    assert (await bridge.client.get("/play/abc.def/x.mp4")).status_code == 404
    forged = urlsafe_b64encode(b"a.b.9999999999").decode().rstrip("=")
    assert (await bridge.client.get(f"/play/{forged}.0/x.mp4")).status_code == 404


class MediaFlowFake(BaseHTTPRequestHandler):
    bodies: list = []
    answer = "http://mediaflow.test/proxy/stream?d=chiffre"

    def log_message(self, *args):
        pass

    def do_POST(self):
        type(self).bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        data = json.dumps({"url": type(self).answer}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def mediaflow():
    MediaFlowFake.bodies = []
    MediaFlowFake.answer = "http://mediaflow.test/proxy/stream?d=chiffre"
    server, url = start_server(MediaFlowFake)
    yield url
    server.shutdown()
    server.server_close()


def private_entry(media: str) -> dict:
    link = {
        "url": f"{media}/private/demo.mp4",
        "headers": {"Authorization": "Bearer media-secret"},
    }
    return {
        "id": "p",
        "name": "Film.2020.FRENCH.1080p.WEB",
        "imdb_id": "tt0000002",
        "links": [link],
    }


async def test_secret_headers_need_mediaflow(bridge_factory, tmp_path, media):
    bridge = await bridge_factory([catalog_provider(tmp_path, [private_entry(media)])])
    assert await bridge.streams("tt0000002") == []


async def test_secret_headers_go_through_mediaflow(bridge_factory, tmp_path, media, mediaflow):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [private_entry(media)])],
        mediaflow_url=mediaflow,
        mediaflow_api_password="mot-de-passe-mf",
    )
    [stream] = await bridge.streams("tt0000002")
    assert stream["url"] == MediaFlowFake.answer
    assert "media-secret" not in json.dumps(stream)
    body = MediaFlowFake.bodies[0]
    assert body["destination_url"] == f"{media}/private/demo.mp4"
    assert body["request_headers"] == {"Authorization": "Bearer media-secret"}


async def test_mediaflow_leaking_answer_is_refused(bridge_factory, tmp_path, media, mediaflow):
    MediaFlowFake.answer = "http://mediaflow.test/?api_password=mot-de-passe-mf"
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [private_entry(media)])],
        mediaflow_url=mediaflow,
        mediaflow_api_password="mot-de-passe-mf",
    )
    assert await bridge.streams("tt0000002") == []
