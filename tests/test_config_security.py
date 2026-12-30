"""Réglages, secrets, journaux, lecture signée et MediaFlow."""

from __future__ import annotations

import logging
import time
from base64 import urlsafe_b64encode
from urllib.parse import urlsplit

import pytest

from conftest import catalog_provider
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


def entry_with(url: str, headers: dict) -> dict:
    return {
        "id": "p",
        "name": "Film.2020.FRENCH.1080p.WEB",
        "imdb_id": "tt0000002",
        "links": [{"url": url, "headers": headers}],
    }


async def test_secret_headers_are_never_handed_to_the_player(bridge_factory, tmp_path, media):
    # Contrat modifié le 30/12/2026 : le bridge n'appelle plus MediaFlow. Une
    # source qui exige un secret est indisponible, avec son motif.
    entry = entry_with(f"{media}/private/demo.mp4", {"Authorization": "Bearer media-secret"})
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    assert await bridge.streams("tt0000002") == []
    last = bridge.services.last_qualification["stremio"]
    assert last["excluded_candidates"] == {"entetes_non_transmissibles": 1}


async def test_harmless_headers_go_to_the_player(bridge_factory, tmp_path, media):
    entry = entry_with(f"{media}/needs-agent/demo.mp4", {"user-agent": "FixturePlayer/1.0"})
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    [stream] = await bridge.streams("tt0000002")
    assert stream["url"] == f"{media}/needs-agent/demo.mp4"  # ni relais ni redirection
    hints = stream["behaviorHints"]
    assert hints["proxyHeaders"] == {"request": {"User-Agent": "FixturePlayer/1.0"}}
    assert hints["notWebReady"] is True
