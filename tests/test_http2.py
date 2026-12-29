"""ALPN réel et garde-fous du SDK, sur des serveurs HTTPS de boucle locale."""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import subprocess
from collections import Counter
from contextlib import suppress

import h2.config
import h2.connection
import h2.events
import httpx
import pytest
import yaml
from pydantic import ValidationError

from conftest import catalog_provider, make_settings, wait_until
from ddl_bridge.config_reload import snapshot
from ddl_bridge.net import safety
from ddl_bridge.net.http import DomainLimiter, FetchError, RateLimited, ResponseTooLarge, SafeHttp
from ddl_bridge.net.safety import BlockedDestination, GuardedBackend, HostPolicy
from ddl_bridge.providers.registry import InstanceConfig, ProviderRegistry
from ddl_bridge.services import Services

HOSTS = frozenset({"a.test", "b.test", "wrong.test"})


@pytest.fixture
def tls(tmp_path, monkeypatch):
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=a.test",
            "-addext",
            "subjectAltName=DNS:a.test,DNS:b.test",
            "-out",
            str(cert),
            "-keyout",
            str(key),
        ],
        check=True,
        capture_output=True,
    )
    original = httpx.create_ssl_context

    def trusted_context(*args, **kwargs):
        context = original(*args, **kwargs)
        context.load_verify_locations(cafile=str(cert))
        return context

    monkeypatch.setattr(httpx, "create_ssl_context", trusted_context)

    async def resolve(host, port):
        assert host in HOSTS or host == "rebind.test"
        return ["127.0.0.1"]

    monkeypatch.setattr(safety, "resolve_host", resolve)

    def server_context(protocols):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        context.set_alpn_protocols(protocols)
        return context

    return server_context


class LocalHttps:
    """H2 via hyper-h2, H1 minimal. Pas de mock du transport client."""

    def __init__(self):
        self.writers = set()
        self.tasks = set()
        self.hits = Counter()
        self.hold = asyncio.Event()
        self.held_connections = []
        self.redirect = ""
        self.server = None

    async def start(self, context):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0, ssl=context)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def url(self, path="/", host="a.test"):
        return f"https://{host}:{self.port}{path}"

    async def reply(self, headers, connection):
        path = headers.get(":path", "/").split("?")[0]
        self.hits[path] += 1
        status, extra = 200, []
        body = json.dumps(
            {
                "cookie": headers.get("cookie", ""),
                "authorization": headers.get("authorization", ""),
                "x-secret": headers.get("x-secret", ""),
                "accept": headers.get("accept", ""),
            }
        ).encode()
        if path == "/redirect":
            status, extra, body = 302, [("location", self.redirect)], b""
        elif path == "/cookie":
            extra = [("set-cookie", "session=only-first; Path=/; Secure")]
        elif path == "/large":
            body = b"x" * 2048
        elif path in ("/hold", "/timeout"):
            self.held_connections.append(connection)
            await self.hold.wait()
        elif path == "/403":
            status, body = 403, b"verification required"
        elif path == "/429":
            status, extra = 429, [("retry-after", "120")]
        elif path == "/post":
            status = 503
        return status, extra, body

    async def handle(self, reader, writer):
        self.writers.add(writer)
        task = asyncio.current_task()
        self.tasks.add(task)
        children = set()
        try:
            if writer.get_extra_info("ssl_object").selected_alpn_protocol() != "h2":
                raw = await reader.readuntil(b"\r\n\r\n")
                first, *lines = raw.decode("ascii").strip().split("\r\n")
                method, path, _ = first.split(" ")
                headers = dict(
                    (k.lower(), v.strip()) for k, v in (line.split(":", 1) for line in lines)
                )
                headers[":path"] = path
                if headers.get("content-length"):
                    await reader.readexactly(int(headers["content-length"]))
                status, extra, body = await self.reply(headers, writer)
                response = [
                    f"HTTP/1.1 {status} Test",
                    f"Content-Length: {len(body)}",
                    "Connection: close",
                    *[f"{k}: {v}" for k, v in extra],
                ]
                writer.write(("\r\n".join(response) + "\r\n\r\n").encode())
                if method != "HEAD":
                    writer.write(body)
                await writer.drain()
                return

            conn = h2.connection.H2Connection(
                config=h2.config.H2Configuration(client_side=False, header_encoding="utf-8")
            )
            conn.initiate_connection()
            writer.write(conn.data_to_send())
            requests = {}

            async def answer(stream_id, headers):
                status, extra, body = await self.reply(headers, writer)
                if headers.get(":method") == "HEAD":
                    body = b""
                conn.send_headers(
                    stream_id,
                    [
                        (":status", str(status)),
                        ("content-length", str(len(body))),
                        *extra,
                    ],
                )
                conn.send_data(stream_id, body, end_stream=True)
                writer.write(conn.data_to_send())
                await writer.drain()

            while data := await reader.read(65536):
                for event in conn.receive_data(data):
                    if isinstance(event, h2.events.RequestReceived):
                        requests[event.stream_id] = dict(event.headers)
                    elif isinstance(event, h2.events.DataReceived):
                        conn.acknowledge_received_data(
                            event.flow_controlled_length, event.stream_id
                        )
                    elif isinstance(event, h2.events.StreamEnded):
                        children.add(
                            asyncio.create_task(
                                answer(event.stream_id, requests.pop(event.stream_id))
                            )
                        )
                writer.write(conn.data_to_send())
                await writer.drain()
        except (OSError, EOFError, asyncio.IncompleteReadError):
            pass
        finally:
            for child in children:
                if not child.done():
                    child.cancel()
            await asyncio.gather(*children, return_exceptions=True)
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
            self.writers.discard(writer)
            self.tasks.discard(task)

    async def close(self):
        self.server.close()
        await self.server.wait_closed()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


@pytest.fixture
async def https_servers(tls):
    both = await LocalHttps().start(tls(["h2", "http/1.1"]))
    only_h1 = await LocalHttps().start(tls(["http/1.1"]))
    try:
        yield both, only_h1
    finally:
        await both.close()
        await only_h1.close()


@pytest.mark.parametrize("value", [None, False, True, "true", 1, [], "invalid"])
def test_config_boolean(value):
    data = {"id": "test", "type": "json_catalog"}
    if value is not None:
        data["allow_http2"] = value
    if value is None or isinstance(value, bool):
        assert InstanceConfig.model_validate(data).allow_http2 is bool(value)
    else:
        with pytest.raises(ValidationError):
            InstanceConfig.model_validate(data)


@pytest.mark.parametrize("enabled", [False, True])
async def test_real_pool_and_limits(enabled):
    policy = HostPolicy(("a.test",), HOSTS)
    client = SafeHttp(policy, allow_http2=enabled)
    try:
        pool = client._client._transport._pool
        assert pool._http1 and pool._http2 is enabled
        assert isinstance(pool._network_backend, GuardedBackend)
        assert pool._network_backend.policy is policy
        assert pool._max_connections == 20
        assert pool._keepalive_expiry == 5
        assert pool._ssl_context.verify_mode == ssl.CERT_REQUIRED
        assert pool._ssl_context.check_hostname
    finally:
        await client.close()
    assert client._client.is_closed


async def test_alpn_sdk_isolation_and_redacted_diagnostic(https_servers, tmp_path, caplog):
    both, only_h1 = https_servers
    registry = ProviderRegistry(DomainLimiter(2))
    registry.load(
        tmp_path,
        [
            catalog_provider(tmp_path, [], "h2source", allow_http2=True, private_hosts=list(HOSTS)),
            catalog_provider(tmp_path, [], "legacy", private_hosts=list(HOSTS)),
        ],
    )
    assert not registry.errors
    first = registry.instances["h2source"].provider.http
    second = registry.instances["legacy"].provider.http
    assert first._client._transport._pool is not second._client._transport._pool
    assert first.limiter is second.limiter
    try:
        caplog.set_level(logging.DEBUG, logger="ddl_bridge.net.http")
        results = await asyncio.gather(
            first.get(
                both.url("/cookie?secret=hidden-secret"),
                headers={"Authorization": "Bearer hidden-auth"},
            ),
            second.get(both.url()),
        )
        assert [r.http_version for r in results] == ["HTTP/2", "HTTP/1.1"]
        assert (await first.get(both.url())).json()["cookie"] == "session=only-first"
        assert not (await second.get(both.url())).json()["cookie"]
        assert (await first.get(only_h1.url())).http_version == "HTTP/1.1"
        assert first.last_response["http2_requested"] is True
        assert first.last_response["http_version"] == "HTTP/1.1"
        assert second.last_response["http2_requested"] is False
        assert "provider=h2source host=a.test status=200 http_version=HTTP/2" in caplog.text
        assert all(
            secret not in caplog.text
            for secret in (
                "hidden-secret",
                "hidden-auth",
                "only-first",
                "/cookie",
            )
        )
    finally:
        await registry.close()
    assert first._client.is_closed and second._client.is_closed


@pytest.mark.parametrize("enabled", [False, True])
async def test_https_security_regressions(https_servers, enabled):
    both, _ = https_servers
    policy = HostPolicy(("a.test", "b.test", "wrong.test", "rebind.test"), HOSTS)
    client = SafeHttp(policy, allow_http2=enabled, timeout=0.3, max_attempts=1)
    try:
        for host in ("rebind.test", "outside.test"):
            with pytest.raises(BlockedDestination):
                await client.get(both.url(host=host))
        with pytest.raises(FetchError):
            await client.get(both.url(host="wrong.test"))  # nom hors SAN, TLS actif
        both.redirect = both.url(host="rebind.test")
        with pytest.raises(BlockedDestination):
            await client.get(both.url("/redirect"))
        both.redirect = both.url(host="b.test")
        result = await client.get(
            both.url("/redirect"),
            headers={
                "Authorization": "Bearer token",
                "Cookie": "secret=1",
                "X-Secret": "secret",
                "Accept": "application/json",
            },
        )
        assert result.json() == {
            "cookie": "",
            "authorization": "",
            "x-secret": "",
            "accept": "application/json",
        }
        with pytest.raises(BlockedDestination):
            await client.post(both.url("/redirect"), json_body={"secret": 1})
        with pytest.raises(ResponseTooLarge):
            await client.get(both.url("/large"), max_bytes=100)
        cut = await client.get(both.url("/large"), max_bytes=100, truncate=True)
        assert len(cut.body) == 100 and cut.truncated
        with pytest.raises(FetchError):
            await client.get(both.url("/timeout"))
        assert (await client.get(both.url("/403"))).status == 403
        assert both.hits["/403"] == 1
        assert (await client.get(both.url("/429"))).status == 429
        with pytest.raises(RateLimited):
            await client.get(both.url())
    finally:
        await client.close()


async def test_multiplexed_requests_still_share_domain_limit_and_no_post_retry(https_servers):
    both, _ = https_servers
    limiter = DomainLimiter(2)
    client = SafeHttp(HostPolicy(None, HOSTS), limiter, allow_http2=True)
    tasks = []
    try:
        assert (await client.get(both.url())).http_version == "HTTP/2"
        tasks = [asyncio.create_task(client.get(both.url("/hold"))) for _ in range(3)]
        await wait_until(lambda: both.hits["/hold"] == 2)
        await asyncio.sleep(0.05)
        assert both.hits["/hold"] == 2
        assert len(set(both.held_connections)) == 1  # 2 streams, une connexion TLS
        both.hold.set()
        assert all(r.http_version == "HTTP/2" for r in await asyncio.gather(*tasks))
        assert both.hits["/hold"] == 3
        assert (await client.post(both.url("/post"), json_body={"test": True})).status == 503
        assert both.hits["/post"] == 1
    finally:
        both.hold.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await client.close()


async def test_reload_only_replaces_changed_http_client(tmp_path):
    settings = make_settings(tmp_path)
    settings.config_dir.mkdir()
    path = settings.config_dir / "providers.yaml"
    first = catalog_provider(tmp_path, [], "first")
    second = catalog_provider(tmp_path, [], "second")
    path.write_text(yaml.safe_dump({"providers": [first, second]}))
    services = Services(settings)
    try:
        old = services.registry.instances["first"].http
        stable = services.registry.instances["second"].http
        first["allow_http2"] = True
        path.write_text(yaml.safe_dump({"providers": [first, second]}))
        assert await services.reload_configuration(snapshot(settings.config_dir))
        new = services.registry.instances["first"].http
        assert new is not old and new.allow_http2 and old._client.is_closed
        assert services.registry.instances["second"].http is stable
        assert not stable.allow_http2 and not stable._client.is_closed
        first["allow_http2"] = "invalid"
        path.write_text(yaml.safe_dump({"providers": [first, second]}))
        assert not await services.reload_configuration(snapshot(settings.config_dir))
        assert services.registry.instances["first"].http is new
    finally:
        await services.close()


def test_yaml_update_only_selected_instance_preserves_comments_and_secrets():
    import runpy
    from pathlib import Path

    enable_http2 = runpy.run_path(
        str(Path(__file__).parents[1] / "scripts" / "enable-provider-http2.py")
    )["enable_http2"]
    source = (
        "# Commentaire\r\nproviders:\r\n"
        "  - id: movix\r\n    type: movix\r\n    allow_render: false # important\r\n"
        "    config:\r\n      token: 'secret' # secret\r\n"
        "  - id: other\r\n    type: other\r\n    config: {}\r\n"
    )
    expected = source.replace("    config:", "    allow_http2: true\r\n    config:", 1)
    assert enable_http2(source, "movix") == expected
    assert enable_http2(expected, "movix") == expected
    explicit = expected.replace("true", "false", 1)
    assert enable_http2(explicit, "movix") == expected
    with pytest.raises(ValueError):
        enable_http2(source, "missing")


async def test_newznab_diagnostics_and_episode_normalization(bridge_factory, tmp_path):
    # Aucun appel à un site tiers : métadonnées et hébergeur fictifs.
    releases = [
        {
            "id": "film",
            "name": "Lab.2024.FRENCH.1080p.WEB-DL",
            "size": 1234,
            "links": [{"url": "https://hoster.demo.invalid/film"}],
        },
        {
            "id": "e3",
            "name": "Lab.S01E03.FRENCH.1080p.WEB-DL",
            "size": 1234,
            "links": [{"url": "https://hoster.demo.invalid/e3"}],
        },
    ]
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, releases, "h2source", allow_http2=True),
        ]
    )
    assert len(await bridge.items(t="movie", q="Lab 2024")) == 1
    assert len(await bridge.items(t="tvsearch", q="Lab", season="1")) == 1
    ep3 = await bridge.items(t="tvsearch", q="Lab", season="1", ep="3")
    ep03 = await bridge.items(t="tvsearch", q="Lab", season="1", ep="03")
    assert len(ep3) == len(ep03) == 1
    assert ep3[0].findtext("guid") == ep03[0].findtext("guid")
    report = (
        await bridge.client.get("/diagnostics.json", headers={"X-API-Key": "admin-key"})
    ).json()
    assert report["providers"][0]["allow_http2"] is True
    assert report["providers"][0]["last_http_response"] is None
    assert report["last_qualification"]["newznab"]["episode"] == 3
    assert report["deliveries"] == []


def test_explicit_null_is_invalid():
    with pytest.raises(ValidationError):
        InstanceConfig.model_validate(
            {
                "id": "test",
                "type": "json_catalog",
                "allow_http2": None,
            }
        )


async def test_h2_refusals_not_retried_with_default_attempts(https_servers):
    both, _ = https_servers
    client = SafeHttp(HostPolicy(None, HOSTS), allow_http2=True)
    try:
        assert (await client.get(both.url("/403"))).status == 403
        assert (await client.get(both.url("/429"))).status == 429
        assert both.hits["/403"] == both.hits["/429"] == 1
        with pytest.raises(RateLimited):
            await client.get(both.url())
    finally:
        await client.close()


def test_debug_configuration_keeps_wire_loggers_quiet():
    import sys

    # Processus séparé : ne pas modifier la configuration de logging de pytest.
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import logging; from ddl_bridge.logging_setup import configure_logging; "
            "configure_logging('DEBUG'); "
            "assert logging.getLogger().level == logging.DEBUG; "
            "assert all(not logging.getLogger(n).isEnabledFor(logging.DEBUG) "
            "for n in ('httpx','httpcore','h2','hpack','hyperframe'))",
        ],
        check=True,
        capture_output=True,
    )
