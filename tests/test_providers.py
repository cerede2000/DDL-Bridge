"""Adaptateurs intégrés et chargement de fournisseurs externes."""

from __future__ import annotations

import json
import shutil
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import start_server
from ddl_bridge.net.http import DomainLimiter
from ddl_bridge.profiles import Profile
from ddl_bridge.providers.registry import ProviderRegistry
from ddl_bridge.sdk import Media, MediaType, ProviderError, Release, SearchQuery

EXAMPLE = Path(__file__).parent.parent / "examples" / "providers" / "example_catalog"
NAME = "Film.2020.FRENCH.1080p.WEB-DL.x264-GRP"


def query(title: str = "Film", year: int = 2020) -> SearchQuery:
    media = Media(type=MediaType.MOVIE, title=title, year=year)
    return SearchQuery(media=media, media_type=MediaType.MOVIE)


class Fake(BaseHTTPRequestHandler):
    """Index de fichiers, WebDAV, Internet Archive et fournisseur distant."""

    requests: list = []

    def log_message(self, *args):
        pass

    def reply(self, status, body, kind="application/json"):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path == "/files/":
            page = (
                f'<a href="?C=N">tri</a><a href="../">parent</a><a href="sous/">sous/</a>'
                f'<a href="{NAME}.mkv">f</a><a href="note.txt">t</a>'
                '<a href="https://ailleurs.example/Hors.2020.mkv">x</a>'
            )
            return self.reply(200, page, "text/html")
        if parts.path == "/files/sous/":
            return self.reply(200, '<a href="Autre.2019.720p.mp4">a</a>', "text/html")
        if parts.path == "/advancedsearch.php":
            type(self).requests.append(parse_qs(parts.query)["q"][0])
            return self.reply(
                200, {"response": {"docs": [{"identifier": "libre"}, {"identifier": "ferme"}]}}
            )
        if parts.path.startswith("/metadata/"):
            identifier = parts.path.rsplit("/", 1)[-1]
            metadata = {"title": "Film", "year": "2020"}
            if identifier == "libre":
                metadata["licenseurl"] = "http://creativecommons.org/licenses/by/3.0/"
            files = [
                {"name": "film.mp4", "format": "h.264", "height": "1080", "size": "1000"},
                {"name": "film.srt", "format": "SubRip"},
            ]
            return self.reply(200, {"metadata": metadata, "files": files})
        return self.reply(404, "")

    def do_PROPFIND(self):
        def item(href, inner):
            return (
                f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{inner}"
                "</d:prop></d:propstat></d:response>"
            )

        body = '<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">'
        body += item("/dav/", "<d:resourcetype><d:collection/></d:resourcetype>")
        body += item(
            f"/dav/{NAME}.mkv",
            "<d:getcontentlength>4200</d:getcontentlength>"
            "<d:getlastmodified>Tue, 01 Dec 2026 10:00:00 GMT</d:getlastmodified>",
        )
        body += "</d:multistatus>"
        type(self).requests.append(self.headers.get("Authorization"))
        return self.reply(207, body, "application/xml")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append((self.path, self.headers.get("Authorization"), body))
        if self.path == "/v1/search":
            release = {"ref": "r1", "name": NAME, "title": "Film", "type": "movie", "year": 2020}
            return self.reply(200, {"releases": [release]})
        if self.path == "/v1/links":
            return self.reply(200, {"candidates": [{"url": "https://1fichier.com/?r1"}]})
        return self.reply(500, "")


@pytest.fixture
def fake():
    Fake.requests = []
    server, url = start_server(Fake)
    yield url
    server.shutdown()
    server.server_close()


@pytest.fixture
async def load(tmp_path):
    opened = []

    async def build(entry: dict) -> ProviderRegistry:
        registry = ProviderRegistry(DomainLimiter())
        registry.load(tmp_path, [entry])
        await registry.start()
        opened.append(registry)
        return registry

    yield build
    for registry in opened:
        await registry.close()


def instance(kind: str, **config) -> dict:
    return {
        "id": "src",
        "type": kind,
        "enabled": True,
        "private_hosts": ["127.0.0.1"],
        "config": config,
    }


async def test_autoindex_stays_under_its_root(load, fake):
    provider = (await load(instance("http_index", base_url=f"{fake}/files/"))).get("src").provider
    releases = await provider.recent(10)
    assert sorted(r.ref for r in releases) == [f"{NAME}.mkv", "sous/Autre.2019.720p.mp4"]
    links = await provider.get_links(releases[0])
    assert links[0].url.startswith(f"{fake}/files/")
    assert [r.title for r in await provider.search(query())] == ["Film"]


async def test_webdav_with_password_file(load, fake, tmp_path):
    secret = tmp_path / "dav"
    secret.write_text("mot-de-passe\n")
    entry = instance(
        "http_index",
        base_url=f"{fake}/dav/",
        mode="webdav",
        username="bridge",
        password_file=str(secret),
    )
    provider = (await load(entry)).get("src").provider
    [release] = await provider.search(query())
    assert release.size == 4200
    assert release.published_at is not None
    [link] = await provider.get_links(release)
    assert link.headers["Authorization"].startswith("Basic ")
    assert Fake.requests[0] == link.headers["Authorization"]


async def test_internet_archive_keeps_only_open_items(load, fake):
    entry = instance("internet_archive", base_url=fake)
    entry["domains"] = ["127.0.0.1"]
    provider = (await load(entry)).get("src").provider
    [release] = await provider.search(query())
    assert release.ref == "libre/film.mp4"
    assert release.resolution == "1080p"
    assert "licenseurl" in Fake.requests[0]
    [link] = await provider.get_links(release)
    assert link.url == f"{fake}/download/libre/film.mp4"
    assert await provider.search(SearchQuery(media_type=MediaType.SERIES, text="Film")) == []


async def test_internet_archive_tells_unread_items_from_empty(load, fake, monkeypatch):
    entry = instance("internet_archive", base_url=fake)
    entry["domains"] = ["127.0.0.1"]
    provider = (await load(entry)).get("src").provider
    read = provider._releases

    async def one_unread(identifier):
        return None if identifier == "ferme" else await read(identifier)

    monkeypatch.setattr(provider, "_releases", one_unread)
    outcome = await provider.search(query())
    assert outcome.status == "partial" and len(outcome.releases) == 1

    async def none_read(identifier):
        return None

    monkeypatch.setattr(provider, "_releases", none_read)
    with pytest.raises(ProviderError):
        await provider.search(query())


async def test_remote_http_protocol(load, fake, tmp_path):
    token = tmp_path / "token"
    token.write_text("jeton-distant")
    entry = instance("remote_http", url=fake, token_file=str(token))
    provider = (await load(entry)).get("src").provider
    [release] = await provider.search(query())
    [link] = await provider.get_links(release)
    assert link.url == "https://1fichier.com/?r1"
    assert [r[0] for r in Fake.requests] == ["/v1/search", "/v1/links"]
    assert Fake.requests[0][1] == "Bearer jeton-distant"


def external(tmp_path, **manifest_changes) -> dict:
    target = tmp_path / "providers" / "example_catalog"
    shutil.copytree(EXAMPLE, target, dirs_exist_ok=True)
    for key, value in manifest_changes.items():
        path = target / "manifest.yaml"
        lines = [x for x in path.read_text().splitlines() if not x.startswith(f"{key}:")]
        path.write_text("\n".join([*lines, f"{key}: {value}"]) + "\n")
    return {
        "id": "csv",
        "type": "example_catalog",
        "enabled": True,
        "trusted": True,
        "config": {"path": str(target / "sample.csv")},
    }


async def test_external_example_plugin(load, tmp_path):
    entry = external(tmp_path)
    registry = await load(entry)
    assert registry.errors == {}
    provider = registry.get("csv").provider
    assert (await provider.healthcheck()).ok
    releases = await provider.recent(100)
    assert releases
    assert await provider.get_links(releases[0])


async def test_untrusted_plugin_is_not_imported(load, tmp_path):
    entry = external(tmp_path)
    entry["trusted"] = False
    registry = await load(entry)
    assert registry.get("csv") is None
    assert "trusted" in registry.errors["csv"]


@pytest.mark.parametrize(
    "changes",
    [
        {"sdk_version": '"2.1"'},
        {"dependencies": "[module_absent_xyz]"},
        {"entrypoint": "../x:Y"},
        {"capabilities": "[inconnue]"},
    ],
)
async def test_invalid_manifest_disables_only_that_provider(load, tmp_path, changes):
    registry = await load(external(tmp_path, **changes))
    assert registry.get("csv") is None
    assert "csv" in registry.errors


async def test_disabled_or_unknown_entries(load, tmp_path):
    registry = await load({"id": "x", "type": "json_catalog", "enabled": False})
    assert registry.instances == {}
    assert registry.errors == {}
    registry = await load({"id": "y", "type": "json_catalog", "enabled": True, "surprise": 1})
    assert "y" in registry.errors


async def test_provider_cannot_reach_undeclared_hosts(load, fake, tmp_path):
    entry = instance("remote_http", url=fake)
    registry = await load(entry)
    http = registry.get("src").http
    from ddl_bridge.net.safety import BlockedDestination

    with pytest.raises(BlockedDestination):
        await http.get("https://example.org/")


def test_release_model_requires_identity():
    with pytest.raises(ValueError):
        Release(name="x", title="x", type="movie")  # type: ignore[call-arg]


def test_default_profile_accepts_everything():
    assert Profile().accepts(Release(ref="a", name="x", title="x", type="movie"))


@pytest.mark.parametrize("status", ["partial", "verification_required"])
async def test_remote_http_explicit_search_outcome(load, fake, monkeypatch, status):
    provider = (await load(instance("remote_http", url=fake))).get("src").provider
    body = {
        "status": status,
        "releases": [{"ref": "r1", "name": NAME, "title": "Film", "type": "movie", "year": 2020}],
    }

    async def remote(path, payload):
        assert path == "/v1/search"
        return body

    monkeypatch.setattr(provider, "_call", remote)
    result = await provider.search(query())
    assert result.status == status
    assert len(result.releases) == (0 if status == "verification_required" else 1)


def test_instance_fingerprints_are_those_of_the_previous_release(tmp_path):
    """Calculées avec 270489f : un écart retirerait toutes les références (GUID,
    NZB émis, remises RDT) à la mise à jour."""
    registry = ProviderRegistry(DomainLimiter(1))
    registry.load(
        tmp_path,
        [
            {
                "id": "cat",
                "type": "json_catalog",
                "enabled": True,
                "config": {"path": "/config/cat.json"},
            },
            {
                "id": "far",
                "type": "remote_http",
                "enabled": True,
                "domains": ["p.example.org"],
                "allow_http2": True,
                "config": {"url": "https://p.example.org"},
            },
        ],
    )
    assert {name: instance.fingerprint for name, instance in registry.instances.items()} == {
        "cat": "51d336615c97999ebb639457fe893b62928dd2e98e763a0f34d0a27e27ac8331",
        "far": "c1ffe9d2797950e5febfea66fcedd42ef596daeff740c042a5fb98c6dff9f3ac",
    }
