"""Revue corrective de la 0.8.0 (REV-01 à REV-09) : un essai par défaut constaté."""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler

import pytest

from conftest import catalog_provider, start_server
from ddl_bridge.integrations.alldebrid import AllDebridClient, AllDebridError
from ddl_bridge.integrations.debrid_account import DebridAccount
from ddl_bridge.net.http import parse_retry_after
from ddl_bridge.sdk import InteractionRequired
from ddl_bridge.testing.debrid_server import File
from test_capabilities import native
from test_debrid_wiring import debrid, one, plugin, search, settings  # noqa: F401
from test_interaction_sessions import SIGNAL
from test_rdt import process, release
from test_stream import LINK, film, offer, stream_settings
from test_stream import Debrid as HosterDebrid

FILM = "tt0000001"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Users:
    """Client AllDebrid réduit à ``/v4/user``."""

    def __init__(self, name: str = "compte-secret") -> None:
        self.name, self.calls = name, 0

    async def user(self):
        self.calls += 1
        await asyncio.sleep(0.02)
        return {"user": {"username": self.name}}

    async def close(self) -> None:
        pass


def account(client=None, clock=None) -> DebridAccount:
    return DebridAccount(client or Users(), key="cle", clock=clock or Clock())


# -- REV-01 : comptes -------------------------------------------------------


async def test_a_declaration_never_hides_an_observed_difference(
    bridge_factory,
    tmp_path,
    debrid,  # noqa: F811
    rdt,
):
    rdt.user_name = "un-autre-compte"
    values = settings(debrid, rdt, debrid_inspection_same_account_as_rdt=True)
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **values)
    assert (await search(bridge)).findall("channel/item") == []
    assert "compte_debrideur_different" in str(dict(bridge.services.excluded))


async def test_concurrent_questions_read_the_identity_once():
    client = Users()
    shared = account(client)
    found = await asyncio.gather(shared.identity(), shared.identity(), shared.identity())
    assert len(set(found)) == 1 and found[0]
    assert client.calls == 1


async def test_the_identity_of_an_account_expires():
    client, clock = Users(), Clock()
    shared = account(client, clock)
    first = await shared.identity()
    clock.now += 3600
    assert shared.known_identity() == ""
    client.name = "autre"
    assert await shared.identity() != first and client.calls == 2


async def test_a_refused_key_has_no_identity_any_more():
    shared = account()
    assert await shared.identity()
    shared.failed(AllDebridError("cle_bloquee"), "inspection")
    assert shared.known_identity() == "" and await shared.identity() == ""


async def test_an_account_that_can_no_longer_be_read_authorizes_nothing(rdt):
    from ddl_bridge.integrations.capabilities import CapabilityService, PublicHosterLists
    from ddl_bridge.integrations.rdt import RdtClient

    clock = Clock()
    client = RdtClient(rdt.url, "bridge", "secret-rdt", timeout=2)
    found = CapabilityService(
        client, PublicHosterLists({"alldebrid": rdt.url}, timeout=2), clock=clock, lists_ttl=0
    )
    try:
        assert (await found.refresh()).account
        rdt.replies["/Api/Settings/Profile"] = (500, "")
        clock.now += 301
        await found.refresh()
        assert found.current().account == ""
    finally:
        await found.close()
        await client.close()


# -- REV-02 : concurrence, quotas, Retry-After ------------------------------


async def test_a_queued_call_is_not_sent_after_a_429():
    shared, sent = account(), []

    async def operation():
        sent.append(1)
        raise AllDebridError("limite_api", 60)

    async def attempt():
        with pytest.raises(AllDebridError) as caught:
            await shared.call("stream", operation)
        return caught.value.code

    codes = await asyncio.gather(*(attempt() for _ in range(8)))
    assert set(codes) == {"limite_api"} and len(sent) == 1


async def test_an_old_success_does_not_clear_a_newer_refusal():
    shared = account()
    release = asyncio.Event()

    async def slow():
        await release.wait()
        return {}

    async def refused():
        raise AllDebridError("cle_invalide")

    first = asyncio.create_task(shared.call("stream", slow))
    await asyncio.sleep(0.01)
    with pytest.raises(AllDebridError):
        await shared.call("inspection", refused)
    release.set()
    await first
    assert shared.blocked("inspection") == shared.blocked("stream") == "cle_invalide"


def test_a_long_retry_after_is_not_cut_short():
    shared = account()
    shared.failed(AllDebridError("limite_api", 3 * 86400), "stream")
    assert shared.retry_in() > 2 * 86400


@pytest.mark.parametrize("value", ["inf", "nan", "-inf", "1e999"])
def test_a_retry_after_that_is_not_a_duration_is_ignored(value):
    assert parse_retry_after(value) is None


# -- REV-05 : réponses de l'API AllDebrid -----------------------------------


@contextmanager
def api(status: int, body: object):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server, url = start_server(Handler)
    try:
        yield url
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (500, {"status": "success", "data": {}}, "erreur_reseau"),
        (403, {"status": "success", "data": {}}, "reponse_invalide"),
        (302, {"status": "success", "data": {}}, "reponse_invalide"),
        (401, {"status": "error", "error": {"code": "AUTH_BAD_APIKEY"}}, "cle_invalide"),
        (200, {"status": "error", "error": {"code": ["x"]}}, "erreur_alldebrid"),
        (200, {"status": True, "data": {}}, "reponse_invalide"),
    ],
)
async def test_an_http_error_is_never_a_success(status, body, code):
    with api(status, body) as url:
        client = AllDebridClient(url, "cle")
        try:
            with pytest.raises(AllDebridError) as caught:
                await client.user()
        finally:
            await client.close()
    assert caught.value.code == code


@pytest.fixture
async def player(bridge_factory, tmp_path):
    fake = HosterDebrid()
    provider = catalog_provider(tmp_path, [film()])
    yield await bridge_factory([provider], **stream_settings(fake)), fake
    fake.server.shutdown()
    fake.server.server_close()


async def test_an_extension_alone_does_not_prove_a_video(player):
    bridge, fake = player
    fake.state.files[LINK] = File(content_type="application/octet-stream")
    response = await bridge.client.get(await offer(bridge))
    assert response.headers["x-ddl-stream-error"] == "format_illisible"


@pytest.mark.parametrize(
    "answer",
    [
        {"delayed": True, "filename": "a.mkv", "filesize": 5},
        {"delayed": "12", "filename": "a.mkv", "filesize": 5},
        {"link": ["x"], "filename": "a.mkv", "filesize": 5},
        {"link": "https://x.invalid/a.mkv", "filename": 7, "filesize": 5},
        {"link": "https://x.invalid/a.mkv", "filename": "a.mkv", "filesize": "5"},
    ],
)
async def test_an_incoherent_unlock_answer_is_refused(player, answer):
    bridge, _ = player
    url = await offer(bridge)
    client = bridge.services.stream.client

    async def unlock(link):
        return answer

    client.unlock = unlock
    response = await bridge.client.get(url)
    assert response.headers["x-ddl-stream-error"] == "reponse_invalide"


# -- REV-03 : contrat Stream ------------------------------------------------


async def test_a_stream_answer_is_private(player):
    bridge, _ = player
    response = await bridge.client.get("/stremio-token-0123456789/stream/movie/tt0000001.json")
    assert response.headers["cache-control"] == "private, max-age=60"


async def direct(bridge_factory, tmp_path, url, **link):
    data = {
        "id": "f",
        "name": "Film.2020.FRENCH.1080p.WEB.x264-GRP",
        "imdb_id": FILM,
        "links": [{"url": url, **link}],
    }
    return await bridge_factory([catalog_provider(tmp_path, [data])])


@pytest.mark.parametrize("extra", ["headers", "query"])
async def test_an_answer_with_temporary_material_is_not_stored(
    bridge_factory, tmp_path, media, extra
):
    url = f"{media}/media/demo.mp4"
    link = {"headers": {"User-Agent": "FixturePlayer/1.0"}}
    if extra == "query":
        url, link = f"{url}?signature=abc", {}
    bridge = await direct(bridge_factory, tmp_path, url, **link)
    response = await bridge.client.get("/stremio-token-0123456789/stream/movie/tt0000001.json")
    assert response.json()["streams"]
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize(
    "headers",
    [
        {"User-Agent": "Bearer abcdef0123456789"},
        {"User-Agent": "Lecteur token=abcdef"},
        {"Accept": "abcdef0123456789abcdef0123456789abcdef"},
        {"Accept-Language": "session=abcdef"},
        {"User-Agent": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"},
    ],
)
def test_an_allowed_header_name_does_not_allow_a_secret_value(headers):
    from ddl_bridge.resolve.stream_offer import playback_headers

    assert playback_headers(headers) is None


@pytest.mark.parametrize(
    "headers",
    [
        {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
        {"User-Agent": "VLC/3.0.20 LibVLC/3.0.20", "Accept": "video/*, */*;q=0.8"},
        {"Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8"},
    ],
)
def test_ordinary_header_values_stay(headers):
    from ddl_bridge.resolve.stream_offer import playback_headers

    assert playback_headers(headers) == headers


# -- REV-04 : le fichier choisi est le fichier remis ------------------------


async def test_a_token_revoked_during_the_resolution_gets_no_redirect(
    bridge_factory, tmp_path, media
):
    bridge = await direct(
        bridge_factory, tmp_path, f"{media}/media/demo.mp4", expires_at=4_000_000_000
    )
    (stream,) = await bridge.streams(FILM)
    path = stream["url"].removeprefix("http://bridge.test")
    resolver = bridge.services.resolver
    original = resolver.resolve

    async def revoke(item, candidate):
        found = await original(item, candidate)
        tokens = bridge.services.tokens
        tokens.revoke(tokens.reference("stremio-token-0123456789"))
        return found

    resolver.resolve = revoke
    response = await bridge.client.get(path)
    assert response.status_code == 404 and "location" not in response.headers


async def test_a_file_of_another_size_is_not_the_chosen_file(player):
    bridge, fake = player
    url = await offer(bridge)
    assert (await bridge.client.get(url)).status_code == 302
    bridge.services.stream.invalidate(LINK)
    fake.state.files[LINK] = File(size=4 * 1024 * 1024)
    response = await bridge.client.get(url)
    assert response.headers.get("x-ddl-stream-error") == "fichier_different"


# -- REV-08 : robustesse ----------------------------------------------------


async def test_an_unlock_nobody_waits_for_is_abandoned(player):
    bridge, fake = player
    fake.state.files[LINK] = File(delayed=1000)
    await offer(bridge)
    stream = bridge.services.stream
    await stream.ensure()
    stream.delayed_wait = 3600

    async def pause(seconds):
        await asyncio.sleep(0.01)

    stream.sleep = pause
    waiting = asyncio.create_task(stream.unlock(LINK))
    await asyncio.sleep(0.6)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    await asyncio.sleep(0.5)  # le temps d'un appel déjà parti
    assert not stream._flights
    before = fake.calls("/v4/link/delayed")
    assert before >= 2  # la préparation était bien suivie
    await asyncio.sleep(0.6)
    assert fake.calls("/v4/link/delayed") == before


async def test_unlocks_in_progress_are_bounded(player):
    bridge, _ = player
    await offer(bridge)
    stream = bridge.services.stream
    await stream.ensure()
    stream.max_flights = 2
    gate = asyncio.Event()

    async def unlock(link):
        await gate.wait()
        raise AllDebridError("erreur_reseau")

    stream.client.unlock = unlock
    links = [f"https://rapidgator.net/file/{n}" for n in range(3)]
    first = [asyncio.create_task(stream.unlock(link)) for link in links[:2]]
    await asyncio.sleep(0.05)
    with pytest.raises(Exception) as caught:
        await asyncio.wait_for(stream.unlock(links[2]), 1)
    assert getattr(caught.value, "code", "") == "service_occupe"
    gate.set()
    await asyncio.gather(*first, return_exceptions=True)


async def test_an_old_hoster_list_stops_authorizing(player):
    bridge, _ = player
    stream = bridge.services.stream
    await stream.ensure()
    assert stream.eligible(LINK) == ""

    async def unreachable(provider):
        from ddl_bridge.integrations.debrid_hosts import DiscoveryError

        raise DiscoveryError("provider_unavailable", None)

    stream.public.fetch = unreachable
    now = stream.clock()
    stream.clock = lambda: now + 86400
    await stream.ensure()
    assert stream.eligible(LINK) == "liste_hebergeurs_indisponible"


# -- REV-09 : métadonnées ---------------------------------------------------


@contextmanager
def matroska(media: str):
    """Sert le média de recette sous un type Matroska, à une adresse sans nom."""
    import urllib.request

    body = urllib.request.urlopen(f"{media}/media/demo.mp4").read()[:4096]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "video/x-matroska")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server, url = start_server(Handler)
    try:
        yield url
    finally:
        server.shutdown()
        server.server_close()


async def test_the_extension_follows_the_content_not_a_guess(bridge_factory, tmp_path, media):
    with matroska(media) as origin:
        bridge = await direct(bridge_factory, tmp_path, f"{origin}/f/abcdef")
        (stream,) = await bridge.streams(FILM)
    assert stream["behaviorHints"]["filename"] == "Film.2020.FRENCH.1080p.WEB.x264-GRP.mkv"


async def test_a_hoster_link_without_a_name_gets_no_invented_container(bridge_factory, tmp_path):
    fake = HosterDebrid()
    link = "https://rapidgator.net/file/0123456789abcdef"
    provider = catalog_provider(tmp_path, [film(links=[{"url": link}])])
    bridge = await bridge_factory([provider], **stream_settings(fake))
    (stream,) = await bridge.streams(FILM)
    fake.server.shutdown()
    fake.server.server_close()
    hints = stream["behaviorHints"]
    assert "filename" not in hints and hints["notWebReady"] is True


async def test_the_size_of_a_pack_is_not_the_size_of_an_episode(bridge_factory, tmp_path):
    fake = HosterDebrid()
    name = "Serie.Exemple.2025.S01E02.FRENCH.1080p.WEB.x264-GRP.mkv"
    data = {
        "id": "s",
        "name": "Serie.Exemple.2025.S01.FRENCH.1080p.WEB.x264-GRP",
        "imdb_id": "tt0000002",
        "size": 30_000_000_000,
        "links": [{"url": f"https://rapidgator.net/file/0123/{name}", "package": "e2"}],
    }
    provider = catalog_provider(tmp_path, [data])
    bridge = await bridge_factory([provider], **stream_settings(fake))
    (stream,) = await bridge.streams("tt0000002:1:2", "series")
    fake.server.shutdown()
    fake.server.server_close()
    assert "videoSize" not in stream["behaviorHints"]


# -- REV-06 : vérification humaine au rendu ---------------------------------


@pytest.fixture
async def renderer(monkeypatch):
    from ddl_bridge.net import safety
    from ddl_bridge.net.http import DomainLimiter
    from ddl_bridge.net.safety import HostPolicy
    from ddl_bridge.resolve.renderer import RenderRules, RenderService
    from test_render_policy import Browser

    async def resolve(*args):
        return ["93.184.216.34"]

    monkeypatch.setattr(safety, "resolve_host", resolve)
    services = []

    class Asking(Browser):
        """La page demande un service de vérification humaine."""

        async def request(self, url, budget, grace=5.0, proxy="", **extra):
            found = await super().request(url, budget, grace, proxy, **extra)
            for lease in self.service.proxy._leases.values():
                lease.denied["client-api.arkoselabs.com"] += 1
            return found

    def build(browser=None):
        browser = browser or Asking()
        service = RenderService(browser, proxy_host="127.0.0.1", limiter=DomainLimiter())
        browser.service = service
        services.append(service)
        rules = RenderRules(("https://recette.example/inter/",))
        return service.scoped("recette", HostPolicy(("recette.example",)), True, rules), browser

    yield build
    for service in services:
        await service.close()


async def test_a_page_that_asks_for_a_human_is_refused_then_left_alone(renderer):
    from ddl_bridge.sdk import RenderFailure
    from test_render_policy import fetched

    scoped, browser = renderer()
    first = await scoped.render(fetched())
    assert first.failure is RenderFailure.HUMAN_VERIFICATION and not first.content
    again = await scoped.render(fetched("https://recette.example/inter/b"))
    assert again.failure is RenderFailure.HUMAN_VERIFICATION
    assert len(browser.calls) == 1


@pytest.mark.parametrize(
    "host",
    ["client-api.arkoselabs.com", "static.geetest.com", "geo.captcha-delivery.com"],
)
async def test_other_verification_services_are_not_loaded(renderer, host):
    from ddl_bridge.net.safety import HostPolicy

    scoped, _ = renderer()
    scoped.policy = HostPolicy(("recette.example", host))
    assert not scoped._filter_allows(host)


# -- revue indépendante de la 0.8.1 -----------------------------------------


def compatible(rdt, clock=None, **options):
    from ddl_bridge.integrations.capabilities import CapabilityService, PublicHosterLists
    from ddl_bridge.integrations.rdt import RdtClient

    client = RdtClient(rdt.url, "bridge", "secret-rdt", timeout=2)
    public = PublicHosterLists({"alldebrid": rdt.url}, timeout=2)
    found = CapabilityService(client, public, clock=clock or Clock(), lists_ttl=0, **options)
    return found, client


async def test_an_account_read_before_a_list_failure_is_kept(rdt):
    from ddl_bridge.integrations.debrid_account import account_identity

    found, client = compatible(rdt)
    try:
        await found.refresh()
        rdt.user_name = "autre"
        rdt.replies["/v4/hosts"] = (500, b"", {})
        await found.refresh()
        assert found.current().account == account_identity("autre")
    finally:
        await found.close()
        await client.close()


async def test_native_mode_without_hoster_discovery_still_reads_the_account(rdt):
    rdt.capabilities = native(status="discovery_unsupported", hosters=[])
    found, client = compatible(rdt, read_account=True)
    try:
        assert (await found.refresh()).account
    finally:
        await found.close()
        await client.close()


async def test_an_observed_difference_survives_a_restart(bridge_factory, tmp_path, rdt, debrid):  # noqa: F811
    rdt.user_name = "un-autre-compte"
    values = settings(debrid, rdt, debrid_inspection_same_account_as_rdt=True)
    first = await bridge_factory([plugin(tmp_path, one(debrid))], **values)
    assert (await first.services.download_policy()).account_check == "different"
    rdt.user_name = None
    second = await bridge_factory([plugin(tmp_path, one(debrid))], **values)
    assert (await second.services.download_policy()).account_check == "different"


async def test_the_account_is_checked_again_just_before_the_hand_off(
    bridge_factory,
    tmp_path,
    rdt,
    debrid,  # noqa: F811
):
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **settings(debrid, rdt))
    (item,) = (await search(bridge)).findall("channel/item")
    response = await bridge.nzb(item)
    rdt.add_file(response.content, "sonarr")
    resolver = bridge.services.resolver
    original = resolver.qualify

    async def changed(*args, **kwargs):
        result = await original(*args, **kwargs)
        rdt.user_name = "un-autre-compte"
        await bridge.services.capabilities.refresh()
        return result

    resolver.qualify = changed
    await process(bridge)
    assert not rdt.link_posts


async def test_an_unnamed_link_is_never_replaced_by_another(bridge_factory, tmp_path, media):
    data = {
        "id": "f",
        "name": "Film.2020.FRENCH.1080p.WEB.x264-GRP",
        "imdb_id": FILM,
        "links": [
            {"url": f"{media}/sized/{size}/{name}", "package": name, "expires_at": 4_000_000_000}
            for size, name in ((1100, "aaa"), (2200, "bbb"))
        ],
    }
    bridge = await bridge_factory([catalog_provider(tmp_path, [data])])
    streams = await bridge.streams(FILM)
    path = streams[0]["url"].removeprefix("http://bridge.test")
    chosen = (await bridge.client.get(path)).headers["location"]
    resolver = bridge.services.resolver
    original = resolver.candidates

    async def gone(item, *, fresh=False):
        return [c for c in await original(item, fresh=fresh) if c.url != chosen]

    resolver.candidates = gone
    response = await bridge.client.get(path)
    assert response.status_code != 302


async def test_the_announced_size_is_the_size_handed_over(bridge_factory, tmp_path):
    fake = HosterDebrid()
    provider = catalog_provider(tmp_path, [film(links=[{"url": LINK, "size": 4_300_000_000}])])
    bridge = await bridge_factory([provider], **stream_settings(fake))
    response = await bridge.client.get(await offer(bridge))
    fake.server.shutdown()
    fake.server.server_close()
    assert response.headers.get("x-ddl-stream-error") == "fichier_different"


async def test_two_mirrors_of_different_sizes_can_both_be_opened(bridge_factory, tmp_path):
    fake = HosterDebrid()
    other = "https://1fichier.com/?abcdef/Film.2020.FRENCH.1080p.WEB.x264-GRP.mkv"
    fake.state.files[other] = File(size=4 * 1024 * 1024)
    links = [{"url": LINK}, {"url": other}]  # deux miroirs, sans nom annoncé
    provider = catalog_provider(tmp_path, [film(links=links)])
    bridge = await bridge_factory([provider], **stream_settings(fake))
    streams = await bridge.streams(FILM)
    codes = []
    for found in streams:
        path = found["url"].removeprefix("http://bridge.test")
        codes.append((await bridge.client.get(path)).status_code)
    fake.server.shutdown()
    fake.server.server_close()
    assert codes == [302, 302]


async def test_a_verification_seen_by_the_browser_is_the_source_s(renderer):
    from ddl_bridge.resolve.renderer import Verdict, rendering
    from test_render_policy import fetched

    scoped, _ = renderer()
    for url in ("https://recette.example/inter/a", "https://recette.example/inter/b"):
        with rendering(None) as trace:
            await scoped.render(fetched(url))
        assert trace.source_statuses() == {Verdict.INTERACTION_REQUIRED}


def test_a_shorter_pause_never_shortens_a_longer_one():
    from ddl_bridge.net.http import DomainLimiter, RateLimited

    limiter = DomainLimiter()
    limiter.pause("source.example", 3600)
    limiter.pause("source.example", 30)
    with pytest.raises(RateLimited) as caught:
        limiter.check("source.example")
    assert caught.value.retry_after > 3500


async def test_a_queued_request_is_not_sent_to_a_host_that_just_refused():
    from ddl_bridge.net.http import DomainLimiter, RateLimited, SafeHttp
    from ddl_bridge.net.safety import HostPolicy

    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            hits.append(1)
            self.send_response(429)
            self.send_header("Retry-After", "600")
            self.send_header("Content-Length", "0")
            self.end_headers()

    server, url = start_server(Handler)
    http = SafeHttp(
        HostPolicy(("127.0.0.1",), frozenset({"127.0.0.1"})), DomainLimiter(1), max_attempts=1
    )
    try:
        found = await asyncio.gather(http.get(url), http.get(url), return_exceptions=True)
    finally:
        await http.close()
        server.shutdown()
        server.server_close()
    assert len(hits) == 1
    assert any(isinstance(f, RateLimited) for f in found)


def test_an_opaque_token_in_a_referer_path_is_refused():
    from ddl_bridge.resolve.stream_offer import playback_headers

    token = "Zm9vYmFyQmF6MTIzNDU2Nzg5MEFCQ0RFRmdoaWprbG0"
    assert playback_headers({"Referer": f"https://source.example/e/{token}"}) is None
    slug = "https://source.example/film/le-seigneur-des-anneaux-le-retour-du-roi-2003"
    assert playback_headers({"Referer": slug}) == {"Referer": slug}


async def test_a_dead_link_does_not_reschedule_the_account_refresh(player):
    bridge, fake = player
    url = await offer(bridge)
    stream = bridge.services.stream
    await stream.ensure()
    before = stream._next_refresh
    fake.state.files[LINK] = File(error="LINK_DOWN")
    await bridge.client.get(url)
    assert stream._next_refresh == before


async def test_only_the_probed_address_is_forgotten(player):
    bridge, fake = player
    await offer(bridge)
    stream = bridge.services.stream
    old = await stream.unlock(LINK)
    stream.invalidate(LINK)
    fake.state.expire(LINK)
    new = await stream.unlock(LINK)
    stream.invalidate(LINK, old)
    assert stream.known(LINK) == new


async def test_a_delayed_file_is_not_asked_again_at_once(player):
    bridge, fake = player
    fake.state.files[LINK] = File(delayed=50)
    await offer(bridge)
    stream = bridge.services.stream
    await stream.ensure()
    pauses: list[float] = []

    async def pause(seconds):
        pauses.append(seconds)

    stream.sleep, stream.delayed_wait = pause, 0
    stream.clock = lambda: 100.0 + sum(pauses)
    for _ in range(3):
        with pytest.raises(Exception) as caught:
            await stream.unlock(LINK)
        assert caught.value.code == "preparation_en_cours"
    assert fake.calls("/v4/link/delayed") == 1


async def test_a_token_revoked_during_the_search_gets_no_answer(bridge_factory, tmp_path, media):
    bridge = await direct(bridge_factory, tmp_path, f"{media}/media/demo.mp4")
    engine = bridge.services.engine
    original = engine.search

    async def revoke(*args, **kwargs):
        result = await original(*args, **kwargs)
        tokens = bridge.services.tokens
        tokens.revoke(tokens.reference("stremio-token-0123456789"))
        return result

    engine.search = revoke
    response = await bridge.client.get("/stremio-token-0123456789/stream/movie/tt0000001.json")
    assert response.status_code == 404


async def test_the_identity_is_not_waited_for_forever():
    class Stuck(Users):
        async def user(self):
            await asyncio.sleep(30)

    shared = account(Stuck())
    assert await asyncio.wait_for(shared.identity(wait=0.05), 1) == ""
    await shared.close()


# -- contre-revue des corrections -------------------------------------------


async def test_another_debrid_account_name_is_not_compared(bridge_factory, tmp_path, rdt, debrid):  # noqa: F811
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **settings(debrid, rdt))
    services = bridge.services
    policy = await services.download_policy()
    other = replace(services.capabilities.current(), provider="realdebrid", account="autre")
    services._account_checked(policy, other, "empreinte")
    assert not services._accounts_differ


async def test_without_discovery_a_past_difference_is_dropped(
    bridge_factory,
    tmp_path,
    rdt,
    debrid,  # noqa: F811
):
    rdt.user_name = "un-autre-compte"
    values = settings(debrid, rdt, debrid_inspection_same_account_as_rdt=True)
    first = await bridge_factory([plugin(tmp_path, one(debrid))], **values)
    assert (await first.services.download_policy()).account_check == "different"
    second = await bridge_factory([plugin(tmp_path, one(debrid))], **values, rdt_discovery="off")
    assert (await second.services.download_policy()).account_check == "declared"


def test_a_hyphenated_title_in_a_referer_is_not_a_token():
    from ddl_bridge.resolve.stream_offer import playback_headers

    page = "https://site.example/film/Le-Comte-De-Monte-Cristo-2024-FRENCH-1080p"
    assert playback_headers({"Referer": page}) == {"Referer": page}


async def test_a_revoked_address_forgets_only_itself(player):
    bridge, fake = player
    url = await offer(bridge)
    stream = bridge.services.stream
    assert (await bridge.client.get(url)).status_code == 302
    forgotten = []
    original = stream.invalidate

    def invalidate(link, only=None):
        forgotten.append(only)
        original(link, only)

    stream.invalidate = invalidate
    fake.state.expire(LINK)
    await bridge.client.get(url)
    assert forgotten and None not in forgotten


async def test_a_renewed_playlist_that_is_alone_is_still_served(bridge_factory, tmp_path):
    class Playlist(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = b"#EXTM3U\n#EXT-X-VERSION:3\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server, url = start_server(Playlist)
    try:
        bridge = await direct(
            bridge_factory, tmp_path, f"{url}/first/play", expires_at=4_000_000_000
        )
        (stream,) = await bridge.streams(FILM)
        path = stream["url"].removeprefix("http://bridge.test")
        resolver = bridge.services.resolver
        original = resolver.candidates

        async def renewed(item, *, fresh=False):
            return [
                c.model_copy(update={"url": f"{url}/second/play"})
                for c in await original(item, fresh=fresh)
            ]

        resolver.candidates = renewed
        response = await bridge.client.get(path)
    finally:
        server.shutdown()
        server.server_close()
    assert response.headers.get("location") == f"{url}/second/play"


async def test_a_confirmed_verification_lets_the_page_be_tried_again(
    bridge_factory, tmp_path, monkeypatch
):
    config = catalog_provider(tmp_path, [release()], domains=["example.test"])
    bridge = await bridge_factory([config])
    services = bridge.services
    instance = services.registry.get("catalogue")
    confirmed = []

    async def search(*args):
        raise InteractionRequired(SIGNAL)

    async def resolve_host(*args):
        return ["93.184.216.34"]

    class Renderer:
        def confirmed(self, provider):
            confirmed.append(provider)

        async def close(self):
            pass

    monkeypatch.setattr("ddl_bridge.net.safety.resolve_host", resolve_host)
    monkeypatch.setattr(instance.provider, "search", search)
    monkeypatch.setattr(instance.provider, "resume_search", search, raising=False)
    await bridge.items(t="movie", q="Film")
    (row,) = services.interactions.list()
    services.renderer = Renderer()
    data = {"id": row["id"], "generation": row["generation"]}
    opened = await bridge.client.post(
        "/admin/api/interactions/resume", json=data, headers={"X-Api-Key": "admin-key"}
    )
    assert opened.status_code == 200
    await services.retry_before(row["id"])
    assert confirmed == ["catalogue"]


async def test_a_delayed_file_waits_from_the_answer_not_the_question(player):
    bridge, fake = player
    fake.state.files[LINK] = File(delayed=50)
    await offer(bridge)
    stream = bridge.services.stream
    await stream.ensure()
    now = [100.0]
    original = stream._call

    async def slow(operation, *args):
        result = await original(operation, *args)
        if operation == stream.client.delayed:
            now[0] += 6  # la question a attendu son tour avant de partir
        return result

    stream._call, stream.clock, stream.delayed_wait = slow, lambda: now[0], 0
    for _ in range(2):
        with pytest.raises(Exception) as caught:
            await stream.unlock(LINK)
        assert caught.value.code == "preparation_en_cours"
    assert fake.calls("/v4/link/delayed") == 1


async def test_an_identity_is_read_again_before_it_expires():
    clock, users = Clock(), Users()
    shared = account(users, clock)
    await shared.identity()
    clock.now += 890
    assert await shared.identity()
    assert users.calls == 2
    await shared.close()
