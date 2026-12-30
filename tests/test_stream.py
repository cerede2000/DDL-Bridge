"""Stream AllDebrid : proposé sans rien débloquer, débloqué à l'ouverture."""

from __future__ import annotations

import asyncio
import threading

import pytest

from ddl_bridge.testing import debrid_server
from ddl_bridge.testing.debrid_server import KEY, File, State, content
from test_rdt import catalog_provider, rdt_settings, release

LINK = "https://rapidgator.net/file/0123456789abcdef/Film.2020.FRENCH.1080p.WEB.x264-GRP.mkv.html"
NAME = "Film.2020.FRENCH.1080p.WEB.x264-GRP.mkv"
RELEASE = "Film.2020.FRENCH.1080p.WEB.x264-GRP"
FILM = "tt0000001"


class Debrid:
    def __init__(self) -> None:
        self.state = State(files={LINK: File()})
        self.server = debrid_server.serve(self.state)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def calls(self, path: str) -> int:
        return sum(found == path for _, found, _ in self.state.calls)

    def files(self) -> list[tuple[str, str, str]]:
        return [c for c in self.state.calls if c[1].startswith("/dl/")]


@pytest.fixture
def debrid():
    fake = Debrid()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def stream_settings(debrid, **extra):
    return {
        "demo": False,
        "stream_alldebrid_enabled": True,
        "stream_alldebrid_api_key": KEY,
        "alldebrid_api_url": debrid.url,
        **extra,
    }


def film(links=None, **extra):
    return release(name=RELEASE, links=links or [{"url": LINK}], **extra)


@pytest.fixture
def build(bridge_factory, tmp_path, debrid):
    async def start(releases=None, **settings):
        provider = catalog_provider(tmp_path, releases or [film()])
        return await bridge_factory([provider], **stream_settings(debrid, **settings))

    return start


def local(url: str) -> str:
    assert url.startswith("http://bridge.test/play/"), url
    return url.removeprefix("http://bridge.test")


async def offer(bridge) -> str:
    (stream,) = await bridge.streams(FILM)
    return local(stream["url"])


async def test_search_offers_the_hoster_without_unlocking_anything(build, debrid):
    bridge = await build()
    (stream,) = await bridge.streams(FILM)
    assert "AllDebrid" in stream["name"] and stream["behaviorHints"]["filename"] == NAME
    assert "rapidgator" not in stream["url"] and "débloqué à la lecture" in stream["description"]
    assert debrid.calls("/v4/link/unlock") == 0 and not debrid.files()
    manifest = await bridge.client.get("/stremio-token-0123456789/manifest.json")
    assert "AllDebrid" in manifest.json()["description"]


async def test_play_unlocks_the_chosen_file_once(build, debrid):
    bridge = await build()
    url = await offer(bridge)
    head = await bridge.client.head(url)
    # Le bridge ne sert pas le fichier : il n'annonce pas de plages.
    assert head.status_code == 200 and "accept-ranges" not in head.headers
    assert debrid.calls("/v4/link/unlock") == 0  # un HEAD ne débloque rien
    answers = await asyncio.gather(*(bridge.client.get(url) for _ in range(5)))
    assert {a.status_code for a in answers} == {302}
    assert len({a.headers["location"] for a in answers}) == 1
    assert debrid.calls("/v4/link/unlock") == 1
    assert [c[2] for c in debrid.files()] == ["bytes=0-0"]  # la sonde, rien d'autre
    assert (await bridge.client.head(url)).status_code == 302  # déjà connu


async def test_stream_never_touches_rdt(bridge_factory, tmp_path, debrid, rdt):
    provider = catalog_provider(tmp_path, [film()])
    settings = {**rdt_settings(rdt), **stream_settings(debrid)}
    bridge = await bridge_factory([provider], **settings)
    assert (await bridge.client.get(await offer(bridge))).status_code == 302
    assert not rdt.link_posts and not rdt.items
    assert not [c for c in rdt.calls if "Torrents" in c]
    assert not bridge.services.delivery.list()


async def test_a_delayed_file_is_polled_then_served_without_a_second_unlock(build, debrid):
    debrid.state.files[LINK] = File(delayed=4)
    bridge = await build()
    url = await offer(bridge)
    stream = bridge.services.stream
    pauses: list[float] = []

    async def pause(seconds):
        pauses.append(seconds)

    stream.sleep, stream.delayed_wait = pause, 5
    stream.clock = lambda: 100.0 + sum(pauses)
    waiting = await bridge.client.get(url)
    assert waiting.status_code == 503
    assert waiting.headers["x-ddl-stream-error"] == "preparation_en_cours"
    assert int(waiting.headers["retry-after"]) >= 5 and set(pauses) == {5.0}
    stream.delayed_wait = 60
    assert (await bridge.client.get(url)).status_code == 302
    assert debrid.calls("/v4/link/unlock") == 1 and set(pauses) == {5.0}


@pytest.mark.parametrize(
    ("changes", "status", "code"),
    [
        ({"error": "LINK_DOWN"}, 404, "fichier_introuvable"),
        ({"error": "LINK_PASS_PROTECTED"}, 403, "lien_protege"),
        ({"error": "LINK_HOST_LIMIT_REACHED"}, 503, "quota_atteint"),
        ({"error": "LINK_HOST_UNAVAILABLE"}, 503, "hebergeur_indisponible"),
        ({"content_type": "text/html"}, 502, "reponse_html"),
        ({"name": "Film.2020.FRENCH.1080p.rar"}, 415, "format_illisible"),
        ({"name": "Film.2020.FRENCH.720p.WEB.x264-GRP.mkv"}, 409, "fichier_different"),
        ({"name": "Autre.Histoire.2019.FRENCH.1080p.mkv"}, 409, "fichier_different"),
    ],
)
async def test_each_failure_has_its_own_diagnostic(build, debrid, caplog, changes, status, code):
    debrid.state.files[LINK] = File(**changes)
    bridge = await build()
    response = await bridge.client.get(await offer(bridge))
    assert (response.status_code, response.headers.get("x-ddl-stream-error")) == (status, code)
    assert bridge.services.stream.status()["errors"] == {code: 1} or status == 409
    for secret in (KEY, "rapidgator.net/file", "/dl/", "compte-secret"):
        assert secret not in caplog.text


async def test_a_server_ignoring_ranges_is_still_redirected_to(build, debrid):
    debrid.state.files[LINK] = File(ranges=False)
    bridge = await build()
    response = await bridge.client.get(await offer(bridge), headers={"Range": "bytes=0-99"})
    assert response.status_code == 302 and response.content == b""


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        (lambda s: setattr(s, "premium", False), "compte_non_premium"),
        (
            lambda s: s.quotas.update(
                rapidgator={"domains": ["rapidgator.net"], "quota": 0, "quotaMax": 5}
            ),
            "quota_atteint",
        ),
        (lambda s: s.hosts["rapidgator"].update(status=False), "hebergeur_indisponible"),
        (lambda s: s.hosts.pop("rapidgator"), "hebergeur_non_pris_en_charge"),
    ],
)
async def test_an_unusable_account_or_host_offers_nothing(build, debrid, media, change, refusal):
    change(debrid.state)
    direct = film([{"url": f"{media}/media/{NAME}"}], ident="m2")
    bridge = await build([film(), direct])
    streams = await bridge.streams(FILM)
    assert len(streams) == 1 and "AllDebrid" not in streams[0]["name"]  # le direct reste
    excluded = bridge.services.last_qualification["stremio"]["excluded_candidates"]
    assert excluded == {f"stream_{refusal}": 1}
    assert debrid.calls("/v4/link/unlock") == 0


async def test_a_bad_key_is_reported_and_direct_sources_keep_working(build, debrid, media):
    direct = film([{"url": f"{media}/media/{NAME}"}], ident="m2")
    bridge = await build([film(), direct], stream_alldebrid_api_key="fausse")
    assert len(await bridge.streams(FILM)) == 1
    assert bridge.services.stream.status()["refusal"] == "cle_invalide"


async def test_without_the_integration_hoster_links_are_not_offered(bridge_factory, tmp_path):
    provider = catalog_provider(tmp_path, [film()])
    bridge = await bridge_factory([provider], demo=False)
    assert bridge.services.stream is None and await bridge.streams(FILM) == []


async def test_a_play_link_stops_working_with_its_token(build, debrid):
    bridge = await build()
    url = await offer(bridge)
    bridge.services.tokens.db.execute("UPDATE tokens SET revoked_at = 1")
    assert (await bridge.client.get(url)).status_code == 404
    assert debrid.calls("/v4/link/unlock") == 0
    assert (await bridge.client.get(url[:-20] + "x" * 20)).status_code == 404


async def test_the_file_behind_the_fake_is_deterministic(debrid):
    assert content("a", 0, 99)[50:60] == content("a", 50, 59)
    assert content("a", 65530, 65545) == content("a", 0, 131071)[65530:65546]


async def test_single_output_sources_only_serve_their_output(build, debrid):
    bridge = await build()
    instance = bridge.services.registry.instances["catalogue"]

    def declare(output):
        instance.manifest = instance.manifest.model_copy(
            update={"capabilities": frozenset({"search", "links", output})}
        )

    declare("download")
    assert await bridge.streams(FILM) == []
    assert len(await bridge.items(t="movie", imdbid=FILM)) == 1
    declare("stream")
    assert len(await bridge.streams(FILM)) == 1
    assert await bridge.items(t="movie", imdbid=FILM) == []


async def test_play_says_why_and_the_console_keeps_the_request(build, debrid):
    bridge = await build()
    url = await offer(bridge)
    stream, bridge.services.stream = bridge.services.stream, None  # éteint depuis la recherche
    off = await bridge.client.get(url)
    assert (off.status_code, off.headers["x-ddl-stream-error"]) == (503, "stream_desactive")
    bridge.services.stream = stream
    debrid.state.files[LINK].error = "NO_SERVER"
    refused = await bridge.client.get(url)
    assert refused.headers["x-ddl-stream-error"] == "serveur_refuse"
    assert bridge.services.stream.unavailable() == "serveur_refuse"
    view = bridge.services.plays.status()
    assert view["refusals"] == {"stream_desactive": 1, "serveur_refuse": 1}
    assert [r["id"] for r in view["recent"]][-1] == refused.headers["x-ddl-stream-request"]
    text = str(view)
    assert "stremio-token" not in text and "rapidgator" not in text


async def test_a_source_with_nothing_to_offer_is_named_apart(build, debrid):
    bridge = await build([film(links=[{"url": LINK}])])
    instance = next(iter(bridge.services.registry.instances.values()))

    async def nothing(release):
        return []

    instance.provider.get_links = nothing
    await bridge.streams(FILM)
    excluded = bridge.services.last_qualification["stremio"]["excluded_candidates"]
    assert excluded == {"aucun_lien": 1}
