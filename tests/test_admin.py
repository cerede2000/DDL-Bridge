"""Lot 3 : console d'administration, ses droits et ses effets."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from conftest import catalog_provider, start_server

KEY = {"X-Api-Key": "admin-key"}
ORIGIN = {"Origin": "http://bridge.test"}
READS = (
    "session",
    "dashboard",
    "providers",
    "cache",
    "profiles",
    "rdt",
    "interactions",
    "maintenance",
    "export",
)
WRITES = {
    "providers/source/test": {},
    "providers/source/reset": {"confirm": True},
    "search": {"query": "Film"},
    "cache/delete": {"key": "0" * 64, "confirm": True},
    "cache/invalidate": {"everything": True, "confirm": True},
    "cache/purge": {"confirm": True},
    "profiles/validate": {"content": "profiles: {}"},
    "profiles/apply": {"content": "profiles: {}", "base_hash": "0" * 64, "confirm": True},
    "rdt/test": {},
    "rdt/progress": {"release": "0" * 32, "profile": "arr"},
    "interactions/resume": {"id": "0" * 32, "generation": 0},
    "logout": {},
}
SECRET = "jeton-tres-secret"


def entry(ident: str, name: str) -> dict:
    return {"id": ident, "name": name, "links": [{"url": f"https://1fichier.com/?{ident}"}]}


FILMS = [
    entry("hd", "Film.2020.FRENCH.1080p.WEB-DL.x264-A"),
    entry("cam", "Film.2020.FRENCH.720p.HDTS.x264-B"),
]


async def build(bridge_factory, tmp_path, **settings):
    return await bridge_factory([catalog_provider(tmp_path, FILMS, name="source")], **settings)


async def login(bridge) -> dict:
    response = await bridge.client.post(
        "/admin/api/login", json={"key": "admin-key"}, headers=ORIGIN
    )
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["csrf"], **ORIGIN}


def config_file(bridge, content: str) -> Path:
    directory = bridge.services.settings.config_dir
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "profiles.yaml"
    path.write_text(content, encoding="utf-8")
    return path


async def test_every_data_route_needs_a_session_or_the_key(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    for path in READS:
        response = await bridge.client.get(f"/admin/api/{path}")
        assert response.status_code == 401, path
        assert response.headers["cache-control"] == "no-store"
    for path, body in WRITES.items():
        response = await bridge.client.post(f"/admin/api/{path}", json=body)
        assert response.status_code == 401, path
    # Ni le Basic du navigateur, ni la clé d'indexeur, ni un jeton Stremio.
    for headers in ({"Authorization": "Basic YWRtaW46YWRtaW4ta2V5"}, {"X-Api-Key": "nzb-key"}):
        assert (await bridge.client.get("/admin/api/dashboard", headers=headers)).status_code == 401
    query = await bridge.client.get("/admin/api/dashboard", params={"apikey": "admin-key"})
    assert query.status_code == 401


async def test_session_csrf_origin_and_logout(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    response = await bridge.client.post(
        "/admin/api/login", json={"key": "admin-key"}, headers=ORIGIN
    )
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" not in cookie
    assert "admin-key" not in cookie
    token = response.json()["csrf"]
    assert (await bridge.client.get("/admin/api/dashboard")).status_code == 200
    body = {"confirm": True}
    refused = [
        {},
        {"X-CSRF-Token": "faux"},
        {"X-CSRF-Token": token, "Origin": "http://ailleurs.example"},
    ]
    for headers in refused:
        response = await bridge.client.post("/admin/api/cache/purge", json=body, headers=headers)
        assert response.status_code == 403, headers
    good = {"X-CSRF-Token": token, **ORIGIN}
    assert (
        await bridge.client.post("/admin/api/cache/purge", json=body, headers=good)
    ).status_code == 200
    # Un formulaire d'un autre site ne sait pas envoyer du JSON.
    form = await bridge.client.post("/admin/api/cache/purge", data=body, headers=good)
    assert form.status_code == 415
    assert (await bridge.client.post("/admin/api/logout", json={}, headers=good)).status_code == 200
    assert (await bridge.client.get("/admin/api/dashboard")).status_code == 401


async def test_https_marks_the_cookie_secure(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    response = await bridge.client.post(
        "/admin/api/login", json={"key": "admin-key"}, headers={"X-Forwarded-Proto": "https"}
    )
    assert "secure" in response.headers["set-cookie"].lower()


async def test_wrong_keys_are_limited_and_never_echoed(bridge_factory, tmp_path, caplog):
    bridge = await build(bridge_factory, tmp_path)
    codes = []
    for _ in range(10):
        response = await bridge.client.post("/admin/api/login", json={"key": SECRET})
        codes.append(response.status_code)
        assert SECRET not in response.text
    assert codes[:8] == [401] * 8 and codes[8:] == [429] * 2
    bad = await bridge.client.post("/admin/api/login", json={"key": [SECRET]})
    assert SECRET not in bad.text and bad.status_code == 400
    assert SECRET not in caplog.text
    # La limite vaut aussi pour l'en-tête des scripts.
    assert (await bridge.client.get("/admin/api/dashboard", headers=KEY)).status_code == 429


async def test_no_cross_origin_access_and_strict_headers(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    preflight = await bridge.client.options(
        "/admin/api/dashboard",
        headers={"Origin": "http://ailleurs.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in preflight.headers
    for path in ("/admin/", "/admin/static/app.js", "/admin/api/dashboard"):
        response = await bridge.client.get(path, headers={"Origin": "http://x.example", **KEY})
        assert "access-control-allow-origin" not in response.headers
        assert response.headers["content-security-policy"].startswith("default-src 'self'")
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["cache-control"] == "no-store"
    # Les lecteurs Stremio gardent le leur.
    version = await bridge.client.get("/version", headers={"Origin": "http://x.example"})
    assert version.headers["access-control-allow-origin"] == "*"
    assert set(version.json()) == {"version", "revision"}


async def test_page_is_self_contained_and_never_writes_html(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    redirect = await bridge.client.get("/admin")
    assert redirect.status_code == 307 and redirect.headers["location"] == "admin/"
    page = (await bridge.client.get("/admin/")).text
    script = (await bridge.client.get("/admin/static/app.js")).text
    assert '<script src="static/app.js"' in page and "http://" not in page
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert forbidden not in script
    assert (await bridge.client.get("/admin/static/routes.py")).status_code == 404
    assert (await bridge.client.get("/admin/static/..%2Froutes.py")).status_code == 404


async def test_prefix_and_disabled_console(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path, public_url="http://bridge.test/ddl")
    assert (await bridge.client.get("/ddl/admin/")).status_code == 200
    response = await bridge.client.post("/ddl/admin/api/login", json={"key": "admin-key"})
    assert response.status_code == 200
    assert (await bridge.client.get("/ddl/admin/api/dashboard")).status_code == 200


async def test_disabled_console_does_not_exist(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path, admin_ui_enabled=False)
    for path in ("/admin/", "/admin/api/dashboard"):
        assert (await bridge.client.get(path, headers=KEY)).status_code == 404


async def test_dashboard_providers_and_masked_configuration(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path, tmdb_api_key=SECRET)
    await bridge.items(t="movie", q="Film")
    bridge.services.registry.get("source").declared["config"]["api_token"] = SECRET
    bridge.services.registry.get("source").declared["config"]["mirror"] = (
        f"https://bob:{SECRET}@example.org/x?apikey={SECRET}"
    )
    dashboard = (await bridge.client.get("/admin/api/dashboard", headers=KEY)).json()
    assert dashboard["providers"] == {"loaded": 1, "available": 1, "load_errors": 0}
    assert dashboard["database"]["ok"] and dashboard["database"]["schema"] == 10
    assert dashboard["search"]["requests"] == 1
    for path in READS:
        response = await bridge.client.get(f"/admin/api/{path}", headers=KEY)
        assert response.status_code == 200, path
        assert SECRET not in response.text, path
        assert "admin-key" not in response.text and "nzb-key" not in response.text
        assert "1fichier.com/?" not in response.text, path
    (provider,) = (await bridge.client.get("/admin/api/providers", headers=KEY)).json()["providers"]
    assert provider["configuration"]["config"]["mirror"] == "https://example.org/…?•••"
    assert provider["http"]["requested"] == "HTTP/1.1"


async def test_provider_test_and_breaker_reset(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    response = await bridge.client.post(
        "/admin/api/providers/source/test", json={"title": "Film"}, headers=KEY
    )
    body = response.json()
    assert body["check"]["ok"] and body["search"]["releases"] == 2
    assert "1fichier" not in response.text
    breaker = bridge.services.engine.breaker
    breaker.failure("source", "auth")
    reset = "/admin/api/providers/source/reset"
    assert (await bridge.client.post(reset, json={}, headers=KEY)).status_code == 409
    assert breaker.state("source")["state"] == "open"
    assert (await bridge.client.post(reset, json={"confirm": True}, headers=KEY)).status_code == 200
    assert breaker.state("source")["state"] == "closed"
    missing = await bridge.client.post("/admin/api/providers/nope/test", json={}, headers=KEY)
    assert missing.status_code == 404


async def test_diagnostic_search_explains_without_links_or_side_effects(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    config_file(bridge, "profiles:\n  arr: {exclude_cam: true, sort: [resolution]}\n")
    from ddl_bridge.services import snapshot

    await bridge.services.reload_configuration(snapshot(bridge.services.settings.config_dir))
    body = {"kind": "movie", "query": "Film", "year": 2020, "qualify": 1}
    response = await bridge.client.post("/admin/api/search", json=body, headers=KEY)
    assert response.status_code == 200, response.text
    report = response.json()
    assert [g["id"] is not None for g in report["groups"]] == [True]
    assert report["groups"][0]["ranking"][0]["criterion"] == "resolution"
    assert report["groups"][0]["qualification"]["status"] in ("utilisable", "inutilisable")
    assert report["rejected"][0]["reasons"] == ["cam"]
    assert report["providers"][0]["status"] == "ok"
    assert "1fichier.com/?" not in response.text and "http" not in json.dumps(report["groups"])
    for table in ("posts", "deliveries"):
        assert bridge.services.db.fetchone(f"SELECT COUNT(*) AS n FROM {table}")["n"] == 0
    again = (await bridge.client.post("/admin/api/search", json=body, headers=KEY)).json()
    assert again["providers"][0]["cached"]
    refreshed = await bridge.client.post(
        "/admin/api/search", json={**body, "refresh": True}, headers=KEY
    )
    assert not refreshed.json()["providers"][0]["cached"]


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "movie"},
        {"kind": "season", "query": "Show"},
        {"kind": "episode", "query": "Show", "season": 1},
        {"query": "Film", "profile": "absent"},
        {"query": "Film", "providers": ["absent"]},
        {"query": "Film", "imdb": "http://x"},
        {"query": "Film", "qualify": 500},
        {"query": "x" * 201},
        {"query": "Film", "url": "http://169.254.169.254/"},
    ],
)
async def test_diagnostic_input_is_validated(bridge_factory, tmp_path, body):
    bridge = await build(bridge_factory, tmp_path)
    response = await bridge.client.post("/admin/api/search", json=body, headers=KEY)
    assert response.status_code == 400, response.text


async def test_cache_browsing_and_destruction(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    (item, _) = await bridge.items(t="movie", q="Film")
    await bridge.nzb(item)
    keep = {
        table: bridge.services.db.fetchone(f"SELECT COUNT(*) AS n FROM {table}")["n"]
        for table in ("releases", "posts", "deliveries")
    }
    assert keep["posts"] == 2
    page = (await bridge.client.get("/admin/api/cache", headers=KEY)).json()
    assert page["total"] == 1 and page["statistics"]["states"]["positive"] == 1
    key = page["entries"][0]["key"]
    for path, body in (
        ("delete", {"key": key}),
        ("invalidate", {"provider": "source"}),
        ("purge", {}),
    ):
        response = await bridge.client.post(f"/admin/api/cache/{path}", json=body, headers=KEY)
        assert response.status_code == 409, path
    nothing = await bridge.client.post(
        "/admin/api/cache/invalidate", json={"confirm": True}, headers=KEY
    )
    assert nothing.status_code == 400
    purge = await bridge.client.post("/admin/api/cache/purge", json={"confirm": True}, headers=KEY)
    assert purge.json() == {"removed": 0}
    removed = await bridge.client.post(
        "/admin/api/cache/invalidate", json={"everything": True, "confirm": True}, headers=KEY
    )
    assert removed.json() == {"removed": 1}
    for table, count in keep.items():
        row = bridge.services.db.fetchone(f"SELECT COUNT(*) AS n FROM {table}")
        assert row["n"] == count, table
    audit = (await bridge.client.get("/admin/api/maintenance", headers=KEY)).json()["audit"]
    assert [a["action"] for a in audit][:2] == ["cache_invalidation", "cache_purge_expires"]


ORIGINAL = "# mes profils\nprofiles:\n  arr: {max_size_gb: 20}  # pas trop gros\n"


async def test_profiles_are_validated_compared_saved_and_backed_up(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    path = config_file(bridge, ORIGINAL)
    from ddl_bridge.services import snapshot

    async def reload() -> bool:
        return await bridge.services.reload_configuration(snapshot(path.parent))

    await reload()

    async def post(name: str, **body):
        return await bridge.client.post(f"/admin/api/profiles/{name}", json=body, headers=KEY)

    seen = (await bridge.client.get("/admin/api/profiles", headers=KEY)).json()
    assert seen["content"] == ORIGINAL and seen["writable"]
    compared = await bridge.client.get(
        "/admin/api/profiles/compare", params={"a": "arr", "b": "default"}, headers=KEY
    )
    assert compared.json()["differences"] == {"max_size_gb": {"a": 20.0, "b": 0.0}}

    for broken in ("profiles: [", "profiles:\n  arr: {max_size_gb: -1}\n", "autre: {}"):
        report = (await post("validate", content=broken)).json()
        assert not report["valid"] and report["errors"]
        refused = await post("apply", content=broken, base_hash=seen["hash"], confirm=True)
        assert refused.status_code == 422
    assert path.read_text(encoding="utf-8") == ORIGINAL

    new = ORIGINAL.replace("20}", "10}")
    report = (await post("validate", content=new)).json()
    assert report["changed"]["arr"]["max_size_gb"] == {"avant": 20.0, "après": 10.0}
    assert (await post("apply", content=new, base_hash=seen["hash"])).status_code == 409
    stale = await post("apply", content=new, base_hash="0" * 64, confirm=True)
    assert stale.status_code == 409
    os.chmod(path, 0o640)
    saved = await post("apply", content=new, base_hash=seen["hash"], confirm=True)
    assert saved.status_code == 200, saved.text
    assert path.read_text(encoding="utf-8") == new  # commentaires compris
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    backup = bridge.services.settings.data_dir / "backups" / saved.json()["backup"]
    assert backup.read_text(encoding="utf-8") == ORIGINAL
    assert not list(path.parent.glob(".profiles-*"))
    assert await reload()
    assert bridge.services.arr_profile.max_size_gb == 10


async def test_removing_a_profile_in_use_is_announced(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    bridge.services.tokens.create("tele")
    config_file(bridge, "profiles:\n  tele: {}\n")
    from ddl_bridge.services import snapshot

    await bridge.services.reload_configuration(snapshot(bridge.services.settings.config_dir))
    response = await bridge.client.post(
        "/admin/api/profiles/validate", json={"content": "profiles: {}\n"}, headers=KEY
    )
    report = response.json()
    assert report["needs_confirmation"] and "tele" in report["warnings"][0]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignore les droits : simulé plus bas")
async def test_read_only_configuration_by_permissions(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    path = config_file(bridge, ORIGINAL)
    path.parent.chmod(0o500)
    try:
        seen = (await bridge.client.get("/admin/api/profiles", headers=KEY)).json()
        assert not seen["writable"]
    finally:
        path.parent.chmod(0o700)


async def test_read_only_configuration_is_reported_not_bypassed(
    bridge_factory, tmp_path, monkeypatch
):
    bridge = await build(bridge_factory, tmp_path)
    path = config_file(bridge, ORIGINAL)
    seen = (await bridge.client.get("/admin/api/profiles", headers=KEY)).json()

    def refused(source, target):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(os, "replace", refused)
    response = await bridge.client.post(
        "/admin/api/profiles/apply",
        json={"content": "profiles: {}\n", "base_hash": seen["hash"], "confirm": True},
        headers=KEY,
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "configuration_en_lecture_seule"
    assert path.read_text(encoding="utf-8") == ORIGINAL
    assert not list(path.parent.glob(".profiles-*"))


async def test_rdt_is_observed_never_driven(bridge_factory, tmp_path, rdt):
    bridge = await build(
        bridge_factory,
        tmp_path,
        rdt_link_delivery_enabled=True,
        rdt_base_url=rdt.url,
        rdt_username="bridge",
        rdt_password="secret-rdt",
    )
    (item, _) = await bridge.items(t="movie", q="Film")
    nzb = (await bridge.nzb(item)).content
    rdt.add_file(nzb)
    for task in rdt.items.values():
        task["downloads"] = [{"bytesDone": 25, "bytesTotal": 100}, {"bytesTotal": 100}]
    check = await bridge.client.post("/admin/api/rdt/test", json={}, headers=KEY)
    assert check.json()["ok"], check.text
    view = await bridge.client.get("/admin/api/rdt", headers=KEY)
    (delivery,) = view.json()["deliveries"]
    assert delivery["state"] == "pending" and delivery["guid"].startswith("ddlb-")
    assert "secret-rdt" not in view.text and view.json()["categories"] == ["sonarr", "radarr"]
    progress = await bridge.client.post(
        "/admin/api/rdt/progress",
        json={"release": delivery["release"], "profile": delivery["profile"]},
        headers=KEY,
    )
    assert (progress.json()["bytes_done"], progress.json()["bytes_total"]) == (25, 200)
    assert not rdt.link_posts and len(rdt.items) == 1
    assert [c for c in rdt.calls if c.startswith("POST")] == ["POST /Api/Authentication/Login"]


async def test_rdt_failure_is_reported(bridge_factory, tmp_path):
    server, url = start_server(__import__("http.server").server.BaseHTTPRequestHandler)
    server.shutdown()
    server.server_close()
    bridge = await build(bridge_factory, tmp_path, rdt_link_delivery_enabled=True, rdt_base_url=url)
    response = await bridge.client.post("/admin/api/rdt/test", json={}, headers=KEY)
    assert response.json()["ok"] is False


async def test_oversized_bodies_and_audit_bound(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    huge = await bridge.client.post(
        "/admin/api/profiles/validate",
        content=b"x" * 1_300_000,
        headers={"Content-Type": "application/json", **KEY},
    )
    assert huge.status_code == 413
    security = bridge.client._transport.app.state.admin
    for number in range(520):
        security.audit("essai", "ok", str(number))
    row = bridge.services.db.fetchone("SELECT COUNT(*) AS n FROM admin_audit")
    assert row["n"] == 500


# Défauts relevés par la relecture de sécurité.


async def test_a_stalled_body_does_not_hold_the_configuration_lock(
    bridge_factory, tmp_path, monkeypatch
):
    from ddl_bridge.api import app as application

    monkeypatch.setattr(application, "BODY_TIMEOUT", 0.3)
    bridge = await build(bridge_factory, tmp_path)
    service = bridge.client._transport.app
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/admin/api/login",
        "raw_path": b"/admin/api/login",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"content-length", b"100")],
        "client": ("127.0.0.1", 1),
        "server": ("bridge.test", 80),
        "scheme": "http",
        "http_version": "1.1",
    }
    chunks = [{"type": "http.request", "body": b"{", "more_body": True}]
    sent: list[dict] = []

    async def receive():
        if chunks:
            return chunks.pop()
        await asyncio.sleep(30)

    async def send(message):
        sent.append(message)

    stalled = asyncio.create_task(service(scope, receive, send))
    await asyncio.sleep(0.05)
    async with asyncio.timeout(1):
        async with bridge.services.configuration.write():
            pass
    await stalled
    assert sent[0]["status"] == 408


async def test_diagnostics_pages_share_the_key_limit(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    good = await bridge.client.get("/diagnostics.json", headers=KEY)
    assert good.status_code == 200 and good.headers["cache-control"] == "no-store"
    for _ in range(8):
        await bridge.client.get("/diagnostics.json", headers={"X-Api-Key": "faux"})
    for path, headers in (("/diagnostics.json", KEY), ("/admin/api/dashboard", KEY)):
        assert (await bridge.client.get(path, headers=headers)).status_code == 429


async def test_repeated_refusals_do_not_erase_the_audit(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    security = bridge.client._transport.app.state.admin
    security.audit("profils", "ok", "sauvegarde")
    for _ in range(700):
        security.audit("connexion", "refusee")
    rows = bridge.services.db.fetchall("SELECT outcome FROM admin_audit")
    assert sorted(r["outcome"] for r in rows) == ["ok", *["refusee"] * 50]


async def test_hostile_inputs_are_refused_cleanly(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    deep = await bridge.client.post(
        "/admin/api/login",
        content=b"[" * 100_000,
        headers={"Content-Type": "application/json"},
    )
    assert deep.status_code == 400
    for media in ("tmdb:99999999999999999999", "tmdb:²", "tt²"):
        response = await bridge.client.get("/admin/api/cache", params={"media": media}, headers=KEY)
        assert response.status_code == 200, media
    bomb = "a: &a [x, x, x]\nprofiles:\n  p: {languages: *a}\n"
    huge = "profiles: {}\n" + "#" * 200_000
    many = "profiles:\n" + "".join(f"  p{i}: {{}}\n" for i in range(150))
    for content in (bomb, huge, many):
        report = await bridge.client.post(
            "/admin/api/profiles/validate", json={"content": content}, headers=KEY
        )
        assert not report.json()["valid"]


async def test_a_test_without_real_check_is_not_a_success(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    url = "/admin/api/providers/source/test"
    empty = (await bridge.client.post(url, json={}, headers=KEY)).json()
    assert empty["check"]["ok"] is None
    found = (await bridge.client.post(url, json={"title": "Film"}, headers=KEY)).json()
    assert found["check"]["ok"] is True and found["search"]["status"] == "ok"


async def save(bridge, content: str):
    seen = (await bridge.client.get("/admin/api/profiles", headers=KEY)).json()
    body = {"content": content, "base_hash": seen["hash"], "confirm": True}
    return seen, await bridge.client.post("/admin/api/profiles/apply", json=body, headers=KEY)


NEW = "# nouveau\nprofiles: {}\n"


async def test_a_link_inside_the_profiles_directory_stays_a_link(bridge_factory, tmp_path):
    bridge = await build(bridge_factory, tmp_path)
    directory = bridge.services.settings.config_dir
    (directory / "versions").mkdir(parents=True)
    target = directory / "versions" / "v2.yaml"
    target.write_text("profiles: {}\n", encoding="utf-8")
    (directory / "profiles.yaml").symlink_to(target)
    _, saved = await save(bridge, NEW)
    assert saved.status_code == 200, saved.text
    assert (directory / "profiles.yaml").is_symlink() and target.read_text() == NEW


@pytest.mark.parametrize("to", ["../ailleurs.yaml", "providers.yaml", "providers/x/conf.yaml"])
async def test_an_unexpected_link_is_never_written_through(bridge_factory, tmp_path, to):
    bridge = await build(bridge_factory, tmp_path)
    directory = bridge.services.settings.config_dir
    target = directory / to
    target.parent.mkdir(parents=True, exist_ok=True)
    directory.mkdir(parents=True, exist_ok=True)
    target.write_text("profiles: {}\n", encoding="utf-8")
    (directory / "profiles.yaml").symlink_to(target)
    seen, saved = await save(bridge, NEW)
    assert seen["writable"] is False and seen["write_blocked"] == "lien_inattendu"
    assert saved.status_code == 409 and target.read_text() == "profiles: {}\n"


async def test_a_dedicated_profiles_directory_leaves_config_untouched(bridge_factory, tmp_path):
    dedicated = tmp_path / "profils"
    dedicated.mkdir()
    bridge = await build(bridge_factory, tmp_path, profiles_dir=dedicated)
    settings = bridge.services.settings
    historic = config_file(bridge, "# historique\nprofiles:\n  arr: {max_results: 1}\n")
    services = bridge.services
    assert await services.reload_configuration(services._observe_configuration())
    assert services.arr_profile.max_results == 1  # tant que le dossier dédié est vide
    before = historic.read_bytes()
    historic.chmod(0o444)
    seen, saved = await save(bridge, "# dédié\nprofiles:\n  arr: {max_results: 2}\n")
    assert saved.status_code == 200, saved.text
    assert seen["path"] == str(historic) and seen["saved_to"] == str(dedicated / "profiles.yaml")
    assert (dedicated / "profiles.yaml").read_text().startswith("# dédié")
    assert historic.read_bytes() == before
    assert next((settings.data_dir / "backups").iterdir()).read_bytes() == before
    assert await services.reload_configuration(services._observe_configuration())
    assert services.arr_profile.max_results == 2
    again, _ = await save(bridge, "profiles: {}\n")
    assert again["path"] == again["saved_to"]
    # Retirer le fichier dédié rend la main à /config.
    (dedicated / "profiles.yaml").unlink()
    assert await services.reload_configuration(services._observe_configuration())
    assert services.arr_profile.max_results == 1


def test_an_empty_profiles_dir_variable_is_ignored():
    from ddl_bridge.config import load_settings

    assert load_settings({"PROFILES_DIR": ""}).profiles_dir is None
    assert str(load_settings({"PROFILES_DIR": "/profiles"}).profiles_target).endswith(
        "profiles/profiles.yaml"
    )


def test_addresses_are_removed_from_free_text():
    from ddl_bridge.admin.redact import scrub
    from ddl_bridge.api.app import loggable_path

    assert scrub("échec https://1fichier.com/?abc ici") == "échec … ici"
    assert "\n" not in loggable_path("/admin/x\nFAUX")
