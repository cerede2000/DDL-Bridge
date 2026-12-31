"""Pipeline de résolution : sondes, pages, expiration, rendu optionnel."""

from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler

import pytest

from conftest import catalog_provider, start_server
from ddl_bridge.net.safety import host_matches
from ddl_bridge.sdk import Candidate, Release, Resolution
from ddl_bridge.sdk import ResolutionState as State
from ddl_bridge.sdk.contracts import PLAYABLE_STATES
from ddl_bridge.testing import media_server

SIZE = media_server.SAMPLE.stat().st_size


@pytest.fixture
async def resolving(bridge_factory, tmp_path, media):
    """Résout une URL donnée à travers une instance de fournisseur autorisée."""

    async def run(path: str, *, settings: dict | None = None, extra: dict | None = None, **link):
        if not hasattr(run, "bridge"):
            provider = catalog_provider(tmp_path, [], domains=["127.0.0.1"], **(extra or {}))
            run.bridge = await bridge_factory([provider], **(settings or {}))
        services = run.bridge.services
        item = services.engine.store(
            Release(provider="catalogue", ref=path, name="X 2020", title="X", type="movie")
        )
        url = path if "://" in path else f"{media}{path}"
        return await services.resolver.resolve(item, Candidate(url=url, **link), fresh=True)

    return run


async def test_empty_head_then_partial_content(resolving):
    result = await resolving("/head-empty/demo.mp4")
    assert result.state == State.PLAYABLE_HTTP
    assert result.size == SIZE
    assert ("GET", "/head-empty/demo.mp4", "bytes=0-1023") in media_server.Handler.hits
    assert not any(method == "HEAD" for method, _, _ in media_server.Handler.hits)


async def test_range_refused_falls_back_to_bounded_get(resolving):
    assert (await resolving("/no-range")).state == State.PLAYABLE_HTTP


async def test_hls_and_meta_refresh(resolving):
    assert (await resolving("/hls/index.m3u8")).state == State.PLAYABLE_HLS
    followed = await resolving("/meta-refresh")
    assert followed.state == State.PLAYABLE_HTTP
    assert followed.url.endswith("/media/demo.mp4")


@pytest.mark.parametrize("path", ["/page", "/fake-video.mp4"])
async def test_html_is_never_a_video(resolving, path):
    result = await resolving(path)
    assert result.state == State.EXTERNAL


@pytest.mark.parametrize(
    ("path", "state"),
    [
        ("/status/401", State.AUTH_REQUIRED),
        ("/status/403", State.AUTH_REQUIRED),
        ("/status/402", State.PREMIUM_REQUIRED),
        ("/status/404", State.UNAVAILABLE),
        ("/status/410", State.EXPIRED),
        ("/status/429", State.RATE_LIMITED),
        ("/status/500", State.UNAVAILABLE),
        ("/loop", State.ERROR),
        ("/redirect/9", State.ERROR),
        ("/redirect-metadata", State.ERROR),
        ("/protected/page", State.INTERACTION_REQUIRED),
    ],
)
async def test_failure_states(resolving, path, state):
    result = await resolving(path)
    assert result.state == state
    assert "http://" not in result.detail


async def test_hoster_link_is_not_fetched(resolving):
    result = await resolving("https://1fichier.com/?abc")
    assert result.state == State.HOSTER_LINK
    assert media_server.Handler.hits == []


async def test_already_expired_candidate(resolving):
    result = await resolving("/media/demo.mp4", expires_at=time.time() - 5)
    assert result.state == State.EXPIRED
    assert media_server.Handler.hits == []


async def test_expired_link_is_renewed_once(bridge_factory, tmp_path, media):
    bridge = await bridge_factory([catalog_provider(tmp_path, [])])
    services = bridge.services
    calls = []

    async def get_links(release):
        calls.append(release.ref)
        expires = time.time() + (3600 if len(calls) > 1 else -5)
        return [Candidate(url=f"{media}/media/demo.mp4", expires_at=expires)]

    services.registry.get("catalogue").provider.get_links = get_links
    item = services.engine.store(
        Release(provider="catalogue", ref="a", name="X 2020", title="X", type="movie")
    )
    result = await services.resolver.qualify([item], PLAYABLE_STATES)
    assert result.usable
    assert len(calls) == 2


async def test_our_timeout_never_freezes_a_link(bridge_factory, tmp_path, media):
    """Un échec dû à NOTRE délai de vérification n'est pas écrit en base : un
    appel suivant réessaie la source au lieu de relire un faux « mort » (cf.
    UNRETAINED, pipeline). C'est ce qui fait échouer les grabs après un timeout."""
    bridge = await bridge_factory([catalog_provider(tmp_path, [], domains=["127.0.0.1"])])
    services = bridge.services
    item = services.engine.store(
        Release(provider="catalogue", ref="a", name="X 2020", title="X", type="movie")
    )
    candidate = Candidate(url=f"{media}/media/demo.mp4")
    provider = services.registry.get("catalogue").provider

    async def timing_out(release, cand):
        raise TimeoutError  # notre budget, pas l'état du lien

    provider.resolve = timing_out
    timed_out = await services.resolver.resolve(item, candidate)
    assert timed_out.state == State.ERROR and timed_out.detail == "delai_depasse"
    assert services.db.count("SELECT COUNT(*) FROM resolutions") == 0  # rien gelé

    calls = []

    async def responsive(release, cand):
        calls.append(cand.url)
        return Resolution(state=State.HOSTER_LINK, url="https://1fichier.com/?x")

    provider.resolve = responsive
    # Sans ``fresh`` : la preuve que rien n'a été figé, c'est que la source est
    # rappelée et rend le vrai lien, pas un refus mémorisé.
    renewed = await services.resolver.resolve(item, candidate)
    assert renewed.state == State.HOSTER_LINK and calls == [candidate.url]


class Solver(BaseHTTPRequestHandler):
    """Double de l'API ``/v1`` de turnsolver."""

    requests: list = []
    html = ""

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append(body)
        payload = json.dumps(
            {
                "status": "ok",
                "message": "Challenge solved!",
                "solution": {"url": body["url"], "status": 200, "response": type(self).html},
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def solver():
    Solver.requests = []
    Solver.html = '<html><a href="/media/demo.mp4">Fichier</a></html>'
    server, url = start_server(Solver)
    yield url
    server.shutdown()
    server.server_close()


def renderer_settings(endpoint: str, enabled: bool = True) -> dict:
    return {"solver_enabled": enabled, "solver_url": endpoint, "solver_timeout_ms": 1000}


async def test_renderer_disabled_by_default(resolving, solver):
    result = await resolving("/js-page", extra={"allow_render": True})
    assert result.state == State.EXTERNAL
    assert Solver.requests == []


async def test_renderer_follows_the_rendered_link(resolving, solver):
    result = await resolving(
        "/js-page", settings=renderer_settings(solver), extra={"allow_render": True}
    )
    assert result.state == State.PLAYABLE_HTTP
    assert [r["cmd"] for r in Solver.requests] == ["request.get"]
    assert "cookies" not in Solver.requests[0]


@pytest.mark.parametrize(
    ("enabled", "extra"),
    [
        (False, {"allow_render": True}),  # solver désactivé
        (True, {"allow_render": False}),  # non activé par fournisseur
    ],
)
async def test_renderer_needs_global_and_provider_permission(resolving, solver, enabled, extra):
    result = await resolving("/js-page", settings=renderer_settings(solver, enabled), extra=extra)
    assert result.state == State.EXTERNAL
    assert Solver.requests == []


async def test_renderer_never_sees_captcha_or_403(resolving, solver):
    options = {"settings": renderer_settings(solver), "extra": {"allow_render": True}}
    assert (await resolving("/protected/a", **options)).state == State.INTERACTION_REQUIRED
    assert (await resolving("/status/403", **options)).state == State.AUTH_REQUIRED
    assert Solver.requests == []


async def test_rendered_captcha_stays_interaction_required(resolving, solver):
    Solver.html = media_server.PROTECTED_PAGE
    result = await resolving(
        "/js-page", settings=renderer_settings(solver), extra={"allow_render": True}
    )
    assert result.state == State.INTERACTION_REQUIRED


async def test_renderer_down_is_not_fatal(resolving):
    result = await resolving(
        "/js-page",
        settings=renderer_settings("http://127.0.0.1:1"),
        extra={"allow_render": True},
    )
    assert result.state == State.EXTERNAL


def test_host_matching_is_not_a_suffix_trick():
    assert host_matches("a.example.org", "example.org")
    assert not host_matches("evilexample.org", "example.org")
