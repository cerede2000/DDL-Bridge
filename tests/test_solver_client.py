"""Client HTTP de turnsolver : contrats ``/v1``, ``/resolve``, ``/loadix/*``,
``/health`` et point de passage des addons. Le service est un double local."""

from __future__ import annotations

import json
import logging
import time
from http.server import BaseHTTPRequestHandler
from typing import ClassVar

import pytest

from conftest import start_server
from ddl_bridge.resolve.solver_client import MAX_ANSWER, TurnsolverClient, check_addon_endpoint
from ddl_bridge.sdk import SolverError

PAGE = "https://exemple.example/page"


class Api(BaseHTTPRequestHandler):
    """Enregistre chaque demande et répond ce que l'essai a prévu par chemin."""

    requests: ClassVar[list[tuple[str, str, dict | None]]] = []
    answers: ClassVar[dict[str, tuple[int, bytes]]] = {}
    delay = 0.0

    def log_message(self, *args):
        pass

    def answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        type(self).requests.append((self.command, self.path, body))
        time.sleep(type(self).delay)
        status, payload = type(self).answers.get(self.path.split("?")[0], (404, b"{}"))
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = answer


def says(path: str, payload: object, status: int = 200) -> None:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    Api.answers[path] = (status, body)


def solution(**changes) -> dict:
    found = {"url": PAGE, "status": 200, "response": "<p>ok</p>", **changes}
    return {"status": "ok", "message": "Challenge solved!", "solution": found}


@pytest.fixture
async def client():
    Api.requests, Api.answers, Api.delay = [], {}, 0.0
    server, url = start_server(Api)
    made = TurnsolverClient(url, timeout_ms=2000, concurrency=1)
    yield made
    await made.close()
    server.shutdown()
    server.server_close()


async def reason(work) -> str:
    with pytest.raises(SolverError) as raised:
        await work
    return raised.value.reason


async def test_request_get_sends_only_what_is_asked(client):
    says(
        "/v1",
        solution(
            headers={"Content-Type": "text/html"},
            cookies=[{"name": "a", "value": "b"}, "x"],
            userAgent="UA",
        ),
    )
    answer = await client.request_get(PAGE, max_timeout_ms=1500)
    assert Api.requests == [
        ("POST", "/v1", {"cmd": "request.get", "url": PAGE, "maxTimeout": 1500})
    ]
    assert (answer.url, answer.status, answer.html) == (PAGE, 200, "<p>ok</p>")
    assert answer.headers == {"content-type": "text/html"}
    assert answer.cookies == [{"name": "a", "value": "b"}] and answer.user_agent == "UA"
    assert answer.challenge_solved


async def test_request_post_carries_session_cookies_and_proxy(client):
    says("/v1", solution() | {"message": "Challenge not detected!"})
    answer = await client.request_post(
        PAGE,
        "a=1",
        session="s",
        session_ttl_minutes=5,
        cookies=[{"name": "c", "value": "d"}],
        proxy="http://proxy.example:8080",
        wait_seconds=2,
        force_browser=True,
    )
    assert not answer.challenge_solved
    [(_, _, sent)] = Api.requests
    assert sent == {
        "cmd": "request.post",
        "url": PAGE,
        "maxTimeout": 2000,
        "postData": "a=1",
        "session": "s",
        "session_ttl_minutes": 5,
        "cookies": [{"name": "c", "value": "d"}],
        "proxy": {"url": "http://proxy.example:8080"},
        "waitInSeconds": 2,
        "forceBrowser": True,
    }


async def test_an_address_ending_in_v1_is_still_understood():
    client = TurnsolverClient("http://turnsolver:8191/v1/")
    assert (client.base_url, client.host, client.port) == (
        "http://turnsolver:8191",
        "turnsolver",
        8191,
    )
    await client.close()


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (500, {"status": "error", "message": "Error: Timeout after 2 s"}, "delai_du_navigateur"),
        (500, {"status": "error", "message": "Error: navigation"}, "page_non_chargee"),
        (502, b"Bad Gateway", "service_en_erreur"),
        (200, b"ok", "reponse_illisible"),
        (200, {"status": "ok"}, "contrat_non_respecte"),
        (200, {"status": "ok", "solution": {"url": PAGE}}, "contrat_non_respecte"),
        (200, b"x" * (3 * 1024 * 1024), "reponse_trop_volumineuse"),
    ],
)
async def test_v1_failures_are_short_codes(client, status, payload, expected):
    says("/v1", payload, status)
    assert await reason(client.request_get(PAGE)) == expected


async def test_sessions(client):
    says("/v1", {"status": "ok", "session": "s1", "sessions": ["s1"]})
    assert await client.session_create("s1", 10) == "s1"
    assert await client.sessions_list() == ["s1"]
    await client.session_destroy("s1")
    assert [body["cmd"] for _, _, body in Api.requests] == [
        "sessions.create",
        "sessions.list",
        "sessions.destroy",
    ]


async def test_resolve_link(client):
    link = "https://dl-protect.example/abc"
    says(
        "/resolve",
        {
            "resolved_url": "https://hoster.invalid/f",
            "cached": True,
            "cache_source": "local",
            "error": None,
        },
    )
    result = await client.resolve_link(link, disable_cache=True)
    assert result.ok and result.resolved_url == "https://hoster.invalid/f"
    assert result.cached and result.cache_source == "local"
    assert Api.requests == [("POST", "/resolve", {"url": link, "disable_cache": True})]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("not a dl-protect link", "not_dlprotect"),
        ("timeout after 180 s", "timeout"),
        ("captcha not solved", "resolution_failed"),
    ],
)
async def test_a_resolution_failure_is_a_result(client, error, expected):
    says("/resolve", {"resolved_url": None, "error": error})
    result = await client.resolve_link("https://dl-protect.example/abc")
    assert not result.ok and result.error == expected


@pytest.mark.parametrize(
    "found", [None, "javascript:alert(1)", "https://u:p@h.example/", "x" * 3000]
)
async def test_a_resolved_address_must_be_a_web_address(client, found):
    says("/resolve", {"resolved_url": found})
    assert await reason(client.resolve_link("https://dl-protect.example/a")) == (
        "contrat_non_respecte"
    )


async def test_turnstile_token_and_loadix_login(client, caplog):
    caplog.set_level(logging.DEBUG)
    says("/loadix/turnstile", {"token": "0.jeton"})
    assert await client.turnstile_token("https://site.example", action="login") == "0.jeton"
    says("/loadix/login", {"accessToken": "secret-acces", "method": "bip39"})
    credentials = {"mnemonic": "secret-mnemonique"}
    assert (await client.loadix_login(credentials))["method"] == "bip39"
    assert [r[1] for r in Api.requests] == ["/loadix/turnstile", "/loadix/login"]
    assert Api.requests[0][2] == {"site_url": "https://site.example", "action": "login"}
    assert "secret" not in caplog.text and "0.jeton" not in caplog.text


async def test_the_error_code_of_the_service_is_kept(client):
    says("/loadix/turnstile", {"error": "secret texte", "code": "site_key_missing"}, 502)
    with pytest.raises(SolverError) as raised:
        await client.turnstile_token("https://site.example")
    assert (raised.value.reason, raised.value.status) == ("site_key_missing", 502)
    assert "secret" not in str(raised.value)


async def test_addon_call_routes_to_the_endpoint(client):
    says("/test/ping", {"pong": True})
    assert await client.addon_call("/test/ping", {"a": 1}) == {"pong": True}
    assert await client.addon_call("/test/ping", {"a": "é b"}, method="get") == {"pong": True}
    assert await client.addon_call("/test/ping") == {"pong": True}
    assert Api.requests == [
        ("POST", "/test/ping", {"a": 1}),
        ("GET", "/test/ping?a=%C3%A9+b", None),
        ("POST", "/test/ping", None),
    ]
    assert await reason(client.addon_call("/test/absent")) == "endpoint_inconnu"
    assert await reason(client.addon_call("/test/ping", method="DELETE")) == "methode_refusee"
    refused = client.addon_call("/test/ping", {"a": [1]}, method="GET")
    assert await reason(refused) == "parametres_refuses"


@pytest.mark.parametrize(
    "endpoint", ["/v1", "/V1", "/v1/x", "/health", "/metrics", "/docs", "/openapi.json"]
)
def test_core_endpoints_are_not_addons(endpoint):
    with pytest.raises(SolverError) as raised:
        check_addon_endpoint(endpoint)
    assert raised.value.reason == "endpoint_reserve"


@pytest.mark.parametrize(
    "endpoint",
    ["test/ping", "//autre.example/x", "/a/../v1", "/a?b=1", "/a#b", "http://x/y", "/a/%2e", ""],
)
def test_an_endpoint_is_a_plain_path(endpoint):
    with pytest.raises(SolverError) as raised:
        check_addon_endpoint(endpoint)
    assert raised.value.reason == "endpoint_refuse"


async def test_health(client):
    says("/health", {"status": "ok", "version": "0.2.1", "addons": []})
    assert (await client.health())["version"] == "0.2.1"
    says("/health", {"status": "down"})
    assert await reason(client.health()) == "contrat_non_respecte"


async def test_an_oversized_answer_is_refused(client):
    says("/test/big", b'"' + b"x" * (MAX_ANSWER + 10) + b'"')
    assert await reason(client.addon_call("/test/big")) == "reponse_trop_volumineuse"


async def test_a_silent_service_is_a_timeout(client):
    says("/test/slow", {})
    Api.delay = 0.6
    assert await reason(client.addon_call("/test/slow", timeout=0.1)) == "service_sans_reponse"


async def test_an_absent_service():
    client = TurnsolverClient("http://127.0.0.1:1")
    try:
        assert await reason(client.health()) == "service_injoignable"
    finally:
        await client.close()
