"""Régressions relevées par la revue de sécurité et d'identité RDT."""

from __future__ import annotations

import gzip
import time
from http.server import BaseHTTPRequestHandler

import pytest

from conftest import catalog_provider, start_server
from ddl_bridge.api.app import loggable_path
from ddl_bridge.net.http import FetchError, ResponseTooLarge, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.profiles import Profile
from ddl_bridge.providers.registry import ProviderRegistry
from ddl_bridge.resolve.pipeline import is_complete, split_packages
from ddl_bridge.sdk import Candidate, Media, MediaType, Release, SearchQuery

NAME = "Film.2020.FRENCH.1080p.WEB"


def entry(ident: str, *links: dict, name: str = NAME, **extra) -> dict:
    return {"id": ident, "name": name, "links": list(links), **extra}


def film(services, provider: str = "catalogue") -> str:
    release = Release(provider=provider, ref="a", name=NAME, title="Film", type="movie", year=2020)
    return services.engine.store(release).id


async def test_one_package_per_hoster_across_sources(bridge_factory, tmp_path):
    first = catalog_provider(tmp_path, [entry("a", {"url": "https://1fichier.com/?un"})])
    second = catalog_provider(
        tmp_path,
        [
            entry(
                "b",
                {"url": "https://1fichier.com/?deux", "package": "x"},
                {"url": "https://rapidgator.net/file/trois", "package": "y"},
            )
        ],
        name="autre",
    )
    bridge = await bridge_factory([first, second])
    media = Media(type=MediaType.MOVIE, title="Film", year=2020)
    query = SearchQuery(media=media, media_type=MediaType.MOVIE)
    result = await bridge.services.engine.search(Profile(), query)
    links, _ = await bridge.services.links_for(result.groups[0].primary.id, "default")
    assert sorted(links) == ["https://1fichier.com/?un", "https://rapidgator.net/file/trois"]


def test_opaque_links_named_by_filename_form_one_archive():
    parts = [
        Candidate(url=f"https://1fichier.com/?{n}", filename=f"F.part{n}.rar") for n in (1, 2, 3)
    ]
    [(_, grouped)] = split_packages(parts)
    assert len(grouped) == 3
    assert is_complete(grouped)
    [(_, missing)] = split_packages([parts[0], parts[2]])
    assert not is_complete(missing)


def test_two_archives_on_one_host_stay_apart():
    links = [
        Candidate(url=f"https://rg.to/file/{i}/{stem}.part{n}.rar.html")
        for i, (stem, n) in enumerate([("A", 1), ("A", 2), ("B", 1)])
    ]
    assert sorted(len(group) for _, group in split_packages(links)) == [1, 2]


async def test_homonyms_are_not_merged(bridge_factory, tmp_path):
    name = "The.Office.S01E01.FRENCH.720p"
    link = {"url": "https://1fichier.com/?x"}
    catalog = catalog_provider(
        tmp_path,
        [
            entry("uk", link, name=name, imdb_id="tt0290978"),
            entry("us", link, name=name, imdb_id="tt0386676"),
        ],
    )
    bridge = await bridge_factory([catalog])
    query = SearchQuery(media_type=MediaType.SERIES, text="The Office")
    result = await bridge.services.engine.search(Profile(), query)
    assert len(result.groups) == 2
    for group in result.groups:
        item = group.primary
        assert bridge.services.siblings(item, Profile()) == [item]


async def test_uncertain_posts_are_counted_apart_from_polls(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, [])])
    delivery = bridge.services.delivery
    delivery.expect("http://x/releases/default/a", "default", "a", "A")
    for _ in range(5):  # sondages avant que RDT ne crée la tâche
        delivery._later(delivery.get("http://x/releases/default/a"), "pending", "attente")
    current = delivery.get("http://x/releases/default/a")
    assert current.attempts == 5
    assert current.post_attempts == 0


async def test_new_grab_extends_an_open_delivery(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, [])])
    delivery = bridge.services.delivery
    post = "http://x/releases/default/a"
    delivery.expect(post, "default", "a", "A")
    delivery._update(post, deadline_at=time.time() + 60, next_attempt_at=time.time() + 300)
    delivery._update(post, post_attempted_at=1.0, post_attempts=1)
    delivery.expect(post, "default", "a", "A")
    current = delivery.get(post)
    assert current.deadline_at > time.time() + 3600
    assert current.next_attempt_at < time.time() + 5
    assert current.post_attempts == 1


class Compressed(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        payload = b"A" * 2_000_000
        if self.path == "/double":
            body, encoding = gzip.compress(gzip.compress(payload)), "gzip, gzip"
        elif self.path == "/bomb":
            body, encoding = gzip.compress(payload), "gzip"
        else:
            body, encoding = gzip.compress(b'{"ok": true}'), "gzip"
        self.send_response(200)
        self.send_header("Content-Encoding", encoding)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


async def test_compressed_answers_stay_bounded():
    server, url = start_server(Compressed)
    client = SafeHttp(HostPolicy(None, frozenset({"127.0.0.1"})))
    try:
        assert (await client.get(f"{url}/small")).json() == {"ok": True}
        with pytest.raises(FetchError):
            await client.get(f"{url}/double", max_bytes=1024)
        with pytest.raises(ResponseTooLarge):
            await client.get(f"{url}/bomb", max_bytes=1024)
        cut = await client.get(f"{url}/bomb", max_bytes=1024, truncate=True)
        assert len(cut.body) == 1024
    finally:
        await client.close()
        server.shutdown()
        server.server_close()


def redirect_to(target: str):
    class Redirect(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()

    return Redirect


async def test_secret_headers_are_dropped_when_the_origin_changes(bridge_factory, tmp_path, media):
    server, url = start_server(redirect_to(f"{media}/media/demo.mp4"))
    bridge = await bridge_factory([catalog_provider(tmp_path, [])])
    services = bridge.services
    item = services.engine.load(film(services))
    candidate = Candidate(url=f"{url}/f", headers={"Authorization": "Basic secret"})
    result = await services.resolver.resolve(item, candidate)
    server.shutdown()
    server.server_close()
    assert result.url == f"{media}/media/demo.mp4"
    assert not result.needs_headers  # rien à confier à MediaFlow pour cet autre hôte


def test_tokens_never_reach_the_access_log():
    assert loggable_path("/court123/configure") == "/<jeton>/configure"
    assert "SECRET" not in loggable_path("/SECRET/catalog/movie/x.json")
    assert loggable_path("/api") == "/api"


def test_configuration_errors_do_not_echo_secrets(tmp_path):
    registry = ProviderRegistry(limiter=None)
    registry.load(tmp_path, [{"id": "x", "type": "json_catalog", "password": "SECRET"}])
    assert "password" in registry.errors["x"]
    assert "SECRET" not in registry.errors["x"]
    from ddl_bridge.config import load_settings

    with pytest.raises(ValueError) as error:
        load_settings({"RDT_BASE_URL": "http://admin:SECRET@rdt"})
    assert "SECRET" not in str(error.value)
