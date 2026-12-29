"""Browser control and network contracts, no real providers or downloads."""

from __future__ import annotations

import asyncio
import base64
import time

import httpx
import pytest
from pydantic import ValidationError

from conftest import catalog_provider
from ddl_bridge.manual_browser.egress import ManualEgress
from ddl_bridge.manual_browser.protocol import Input, Start, allowed_url, grant, verify_grant
from ddl_bridge.manual_browser.server import Manager, Session, create_app
from ddl_bridge.sdk import InteractionSignal
from test_rdt import release

KEY = "manual-browser-key-" + "x" * 40
PROXY_KEY = "manual-egress-key-" + "y" * 40
SIGNAL = InteractionSignal(stage="login", reason="human_verification")


def spec(ident="a" * 32, **kwargs):
    return Start.model_validate(
        {
            "id": ident,
            "url": "https://example.test/account",
            "hosts": ["example.test"],
            "expires_at": time.time() + 100,
            **kwargs,
        }
    )


class Driver:
    def __init__(self):
        self.opened, self.closed, self.events = [], [], []
        self.failure = False

    async def open(self, request):
        if self.failure:
            raise OSError("private diagnostic")
        self.opened.append(request)
        return Session(request, object(), object(), object(), object())

    async def frame(self, session):
        return b"\xff\xd8synthetic-jpeg\xff\xd9"

    async def input(self, session, event):
        self.events.append((session.spec.id, event))

    async def close(self, session):
        self.closed.append(session.spec.id)


def proxy_request(ident, token, host="example.test", port=443):
    auth = base64.b64encode(f"{ident}:{token}".encode()).decode()
    return f"CONNECT {host}:{port} HTTP/1.1\r\nProxy-Authorization: Basic {auth}\r\n\r\n".encode()


@pytest.mark.parametrize(
    "event",
    [
        {"kind": "click", "x": -1, "y": 2},
        {"kind": "click", "x": 1120, "y": 2},
        {"kind": "scroll", "x": 1, "y": 2, "delta": 1201},
        {"kind": "key", "key": "Control+Shift+I"},
        {"kind": "text", "text": "a\n"},
        {"kind": "text", "text": "a", "url": "https://example.test"},
        {"kind": "execute", "text": "alert(1)"},
        {"kind": "reload", "text": "unexpected"},
    ],
)
def test_closed_input_protocol(event):
    with pytest.raises(ValidationError):
        Input.model_validate(event)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.test",
        "https://outside.test",
        "https://sub.example.test",
        "https://example.test:444",
        "https://127.0.0.1",
        "file:///etc/passwd",
        "https://user@example.test",
    ],
)
def test_exact_url_allowlist(url):
    assert not allowed_url(url, ("example.test",))


@pytest.mark.parametrize(
    "hosts",
    [
        ["*.example.test"],
        ["127.0.0.1"],
        ["localhost"],
        ["example.test", "10.0.0.1"],
    ],
)
def test_invalid_hosts(hosts):
    with pytest.raises(ValidationError):
        spec(hosts=hosts)


def test_proxy_grant_rejects_reuse_on_other_host_session_and_expiry():
    req = spec()
    tok = grant(PROXY_KEY, req)
    proxy = ManualEgress(PROXY_KEY)
    assert proxy.authorize(proxy_request(req.id, tok))[:2] == (req.id, "example.test")
    for args in [
        (req.id, tok, "sub.example.test"),
        (req.id, tok, "127.0.0.1"),
        (req.id, tok, "example.test", 80),
        ("b" * 32, tok),
        (req.id, tok + "x"),
    ]:
        with pytest.raises(ValueError):
            proxy.authorize(proxy_request(*args))
    with pytest.raises(ValueError):
        proxy.authorize(b"GET http://example.test/ HTTP/1.1\r\n\r\n")
    with pytest.raises(PermissionError):
        proxy.authorize(b"CONNECT example.test:443 HTTP/1.1\r\n\r\n")
    with pytest.raises(ValueError):
        verify_grant(
            PROXY_KEY,
            grant(PROXY_KEY, req.model_copy(update={"expires_at": time.time() - 2})),
            req.id,
            "example.test",
        )


async def test_proxy_rejects_rebinding_and_mixed_private_answers(monkeypatch):
    proxy = ManualEgress(PROXY_KEY)
    req = spec()

    async def addresses(*args):
        return ["93.184.216.34", "127.0.0.1"]

    monkeypatch.setattr("ddl_bridge.manual_browser.egress.resolve_host", addresses)
    server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
    try:
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", server.sockets[0].getsockname()[1]
        )
        writer.write(proxy_request(req.id, grant(PROXY_KEY, req)))
        await writer.drain()
        assert b"403 Forbidden" in await reader.read()
        writer.close()
        await writer.wait_closed()
    finally:
        server.close()
        await server.wait_closed()


async def test_sidecar_capacity_expiration_and_auth():
    driver = Driver()
    manager = Manager(driver)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(KEY, manager)), base_url="http://sidecar"
    ) as client:
        auth = {"Authorization": f"Bearer {KEY}"}
        first, second = spec(), spec("b" * 32)
        assert (
            await client.post("/sessions", json=first.model_dump(mode="json"))
        ).status_code == 401
        for item in (first, second):
            assert (
                await client.post("/sessions", json=item.model_dump(mode="json"), headers=auth)
            ).status_code == 200
        assert (
            await client.post(
                "/sessions", json=spec("c" * 32).model_dump(mode="json"), headers=auth
            )
        ).status_code == 429
        assert (await client.get(f"/sessions/{first.id}/frame", headers=auth)).headers[
            "content-type"
        ] == "image/jpeg"
        path = f"/sessions/{first.id}/input"
        assert (
            await client.post(path, headers=auth, json={"kind": "click", "x": 5, "y": 7})
        ).status_code == 200
        assert driver.events[0][0] == first.id
        assert (
            await client.post(path, headers=auth, json={"kind": "text", "text": "secret\n"})
        ).status_code == 400
        manager.sessions[first.id].last -= 121
        await manager.reap()
        assert driver.closed == [first.id]
        assert (await client.get(f"/sessions/{first.id}/frame", headers=auth)).status_code == 404
        assert (await client.delete(f"/sessions/{second.id}", headers=auth)).status_code == 200
        assert not manager.sessions


@pytest.fixture
async def embedded(bridge_factory, tmp_path, monkeypatch):
    cfg = catalog_provider(
        tmp_path,
        [release()],
        domains=["example.test"],
        interaction_url="https://example.test/account",
        interaction_browser_hosts=["static.example.test"],
    )
    bridge = await bridge_factory([cfg], manual_browser_enabled=True, manual_browser_key=KEY)
    service = bridge.services
    fake = Driver()
    manager = Manager(fake)
    await service.manual_browser.http.aclose()
    service.manual_browser.http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(KEY, manager)),
        base_url="http://sidecar",
        headers={"Authorization": f"Bearer {KEY}"},
    )

    async def addresses(*args):
        return ["93.184.216.34"]

    monkeypatch.setattr("ddl_bridge.net.safety.resolve_host", addresses)
    instance = service.registry.get("catalogue")
    fp = service.interaction_fingerprint(instance, "default")
    service.interactions.record_before(
        kind="search",
        member="test-query",
        provider=instance.id,
        profile="default",
        fingerprint=fp,
        account_scope="test-account",
        signal=SIGNAL,
        title="Synthetic",
    )
    row = service.interactions.list()[0]
    return bridge, fake, manager, {"id": row["id"], "generation": row["generation"]}


async def login(client):
    res = await client.post("/admin/api/login", json={"key": "admin-key"})
    assert res.status_code == 200
    return {"X-CSRF-Token": res.json()["csrf"]}


async def test_admin_embed_frame_owner_and_close(embedded):
    bridge, fake, manager, wanted = embedded
    c = bridge.client
    url = "/admin/api/interactions/browser/open"
    assert (await c.post(url, json=wanted)).status_code == 401
    assert (await c.post(url, json=wanted, headers={"X-Api-Key": "admin-key"})).status_code == 403
    headers = await login(c)
    assert (await c.post(url, json=wanted)).status_code == 403
    result = await c.post(url, json=wanted, headers=headers)
    assert result.status_code == 200, result.text
    data = wanted | {"generation": result.json()["generation"]}
    row = bridge.services.interactions.list()[0]
    assert row["state"] == "opened"
    assert fake.opened[0].hosts == ("example.test", "static.example.test")
    frame = "/admin/api/interactions/browser/frame?id=" + wanted["id"]
    event = "/admin/api/interactions/browser/input?id=" + wanted["id"]
    response = await c.get(frame)
    assert response.status_code == 200 and response.content.startswith(b"\xff\xd8")
    assert response.headers["cache-control"] == "no-store"
    assert (await c.post(event, json={"kind": "text", "text": "synthetic"})).status_code == 403
    assert (
        await c.post(event, headers=headers, json={"kind": "text", "text": "synthetic"})
    ).status_code == 200
    assert len(fake.events) == 1
    async with httpx.AsyncClient(transport=c._transport, base_url="http://bridge.test") as other:
        other_headers = await login(other)
        assert (await other.get(frame)).status_code == 404
        assert (
            await other.post("/admin/api/interactions/resume", headers=other_headers, json=data)
        ).status_code == 409
        assert (
            await other.post(
                "/admin/api/interactions/browser/close", headers=other_headers, json=data
            )
        ).status_code == 409
    assert (
        await c.post("/admin/api/interactions/browser/close", headers=headers, json=data)
    ).status_code == 200
    assert not manager.sessions and len(fake.closed) == 1
    assert bridge.services.interactions.list()[0]["state"] == "waiting"
    assert not bridge.services.delivery.list()
    assert (await c.get(frame)).status_code == 404


async def test_start_failure_releases_reservation_and_resume_closes(embedded):
    bridge, fake, manager, wanted = embedded
    c = bridge.client
    headers = await login(c)
    url = "/admin/api/interactions/browser/open"
    fake.failure = True
    assert (await c.post(url, headers=headers, json=wanted)).status_code == 503
    row = bridge.services.interactions.list()[0]
    assert row["state"] == "waiting"
    assert not bridge.services.manual_browser.leases
    fake.failure = False
    wanted["generation"] = row["generation"]
    result = await c.post(url, headers=headers, json=wanted)
    assert result.status_code == 200
    wanted["generation"] = result.json()["generation"]
    assert (
        await c.post("/admin/api/interactions/resume", headers=headers, json=wanted)
    ).status_code == 200
    assert not manager.sessions
    assert bridge.services.interactions.list()[0]["state"] == "resume"
    assert not bridge.services.delivery.list()


async def test_logout_and_profile_invalidation(embedded):
    bridge, _fake, manager, wanted = embedded
    c = bridge.client
    headers = await login(c)
    url = "/admin/api/interactions/browser/open"
    assert (await c.post(url, headers=headers, json=wanted)).status_code == 200
    assert (await c.post("/admin/api/logout", headers=headers, json={})).status_code == 200
    assert not manager.sessions
    assert bridge.services.interactions.list()[0]["state"] == "waiting"
    headers = await login(c)
    wanted["generation"] = bridge.services.interactions.list()[0]["generation"]
    assert (await c.post(url, headers=headers, json=wanted)).status_code == 200
    bridge.services.profiles.pop("default")
    await bridge.services.reap_browsers()
    assert not manager.sessions
    assert not bridge.services.manual_browser.leases


async def test_proxy_forwards_only_to_pinned_public_ip(monkeypatch):
    proxy = ManualEgress(PROXY_KEY)
    req = spec()
    opened = []
    real_open = asyncio.open_connection

    async def echo(reader, writer):
        try:
            payload = await reader.readexactly(4)
            writer.write(payload.upper())
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    endpoint = await asyncio.start_server(echo, "127.0.0.1", 0)

    async def addresses(*args):
        return ["93.184.216.34"]

    async def connect(host, port):
        opened.append((host, port))
        return await real_open("127.0.0.1", endpoint.sockets[0].getsockname()[1])

    monkeypatch.setattr("ddl_bridge.manual_browser.egress.resolve_host", addresses)
    monkeypatch.setattr("ddl_bridge.manual_browser.egress.asyncio.open_connection", connect)
    server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0)
    try:
        reader, writer = await real_open("127.0.0.1", server.sockets[0].getsockname()[1])
        writer.write(proxy_request(req.id, grant(PROXY_KEY, req)))
        await writer.drain()
        assert b"200 Connection established" in await asyncio.wait_for(
            reader.readuntil(b"\r\n\r\n"), 3
        )
        writer.write(b"test")
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(4), 3) == b"TEST"
        assert opened == [("93.184.216.34", 443)]
        assert proxy.usage[req.id][1] == 8
        writer.close()
        await writer.wait_closed()
    finally:
        server.close()
        endpoint.close()
        await server.wait_closed()
        await endpoint.wait_closed()


def test_session_traffic_budget():
    req = spec()
    proxy = ManualEgress(PROXY_KEY)
    proxy.count(req.id, int(req.expires_at), 64 * 1024 * 1024)
    with pytest.raises(ValueError, match="budget"):
        proxy.count(req.id, int(req.expires_at), 1)
