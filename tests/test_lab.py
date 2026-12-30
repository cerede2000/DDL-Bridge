"""P1-04 : le banc doit échouer (code non nul) dès qu'une assertion ne tient pas."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "lab_setup", Path(__file__).parents[1] / "lab/setup.py"
)
lab = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lab)


def task(category: str, ident: int, **extra) -> dict:
    name = {"radarr": "Sintel.2010.MULTi", "sonarr": "Pioneer.One.S01E01.MULTi"}[category]
    return {
        "torrentId": f"t{ident}",
        "type": 2,
        "category": category,
        "rdName": name,
        "postUrl": f"http://ddl-bridge:8787/releases/default/{'0' * 31}{ident}",
        "downloads": [{"path": f"https://hoster.demo.invalid/{ident}/{name}.mkv", "error": None}],
        "error": None,
        **extra,
    }


def good() -> list[dict]:
    return [task("radarr", 1), task("sonarr", 2)]


def stub(
    monkeypatch, tasks, delivered: int = 2, states=("submitted", "submitted"), attempts: int = 1
):
    logs = "INFO ddl_bridge.rdt liens remis à RDT (1)\n" * delivered
    diagnostics = {"deliveries": [{"state": s, "post_attempts": attempts} for s in states]}
    monkeypatch.setattr(lab, "rdt_tasks", lambda: tasks)
    monkeypatch.setattr(lab, "compose", lambda *a: logs)
    monkeypatch.setattr(lab, "bridge_diagnostics", lambda: diagnostics, raising=False)


def test_two_fed_tasks_pass(monkeypatch):
    stub(monkeypatch, good())
    lab.report()


BROKEN = {
    "une_seule_tache": ([task("radarr", 1)], {}),
    "tache_en_trop": ([*good(), task("radarr", 3)], {}),
    "sans_liens": ([task("radarr", 1, downloads=[]), task("sonarr", 2)], {}),
    "erreur": ([task("radarr", 1, error="boom"), task("sonarr", 2)], {}),
    "erreur_de_telechargement": (
        [task("radarr", 1, downloads=[{"path": "x", "error": "boom"}]), task("sonarr", 2)],
        {},
    ),
    "categorie": ([task("radarr", 1), task("radarr", 2)], {}),
    "pas_du_direct": ([task("radarr", 1, type=1), task("sonarr", 2)], {}),
    "autre_url": ([task("radarr", 1, postUrl="http://autre/x"), task("sonarr", 2)], {}),
    "mauvaise_release": ([task("radarr", 1, rdName="Autre.2010"), task("sonarr", 2)], {}),
    "double_remise": (good(), {"delivered": 3}),
    "second_envoi_refuse": (good(), {"attempts": 2}),
    "remise_en_echec": (good(), {"states": ("submitted", "failed")}),
}


@pytest.mark.parametrize("case", BROKEN)
def test_broken_chain_exits_non_zero(monkeypatch, case):
    tasks, options = BROKEN[case]
    stub(monkeypatch, tasks, **options)
    with pytest.raises(SystemExit) as stop:
        lab.report()
    assert stop.value.code not in (0, None)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """Une attente qui n'aboutit pas échoue aussitôt au lieu de durer."""

    def once(label, probe, seconds=0):
        value = probe()
        if not value:
            raise SystemExit(f"ÉCHEC : {label}")
        return value

    monkeypatch.setattr(lab, "wait", once)


def aiostreams_with(monkeypatch, path: str | None, *, named: bool = True):
    """Un flux par œuvre ; « {name} » reçoit le nom de la release attendue."""

    def call(url, body=None, method=None, key="", timeout=90):
        if url.endswith("/api/v1/user"):
            return {"data": {"uuid": "u", "encryptedPassword": "p"}}
        if "/stream/" not in url:
            return {"success": True}
        if path is None:
            return {"streams": []}
        name = lab.EXPECTED["radarr" if "/movie/" in url else "sonarr"] + "MULTi.mp4"
        stream = {"name": "x", "url": path.replace("{name}", name)}
        if named:
            stream["behaviorHints"] = {"filename": name}
        return {"streams": [stream]}

    monkeypatch.setattr(lab, "call", call)


def test_no_stream_exits_non_zero(monkeypatch):
    aiostreams_with(monkeypatch, None)
    with pytest.raises(SystemExit):
        lab.aiostreams()


def test_playable_stream_is_really_read(monkeypatch, media):
    aiostreams_with(monkeypatch, media + "/media/{name}")
    lab.aiostreams()


@pytest.mark.parametrize("path", ["/status/404", "/no-range", "/page"])
def test_unplayable_stream_exits_non_zero(monkeypatch, media, path):
    aiostreams_with(monkeypatch, media + path + "?{name}")
    with pytest.raises(SystemExit):
        lab.aiostreams()


@pytest.mark.parametrize("path, named", [("/media/{name}", False), ("/media/Un.Autre.mp4", True)])
def test_another_file_exits_non_zero(monkeypatch, media, path, named):
    aiostreams_with(monkeypatch, media + path, named=named)
    with pytest.raises(SystemExit):
        lab.aiostreams()


def test_unknown_step_exits_non_zero():
    with pytest.raises(SystemExit) as stop:
        lab.main(["chian"])
    assert stop.value.code not in (0, None)


def headers_with(monkeypatch, media, *, stream: dict | None = None, secret: bool = False):
    """Banc « headers » simulé : « stream » remplace le flux direct du bridge."""
    url = media + "/needs-agent/" + lab.AGENT_NAME + "mp4"
    proxied = "http://127.0.0.1:13000/api/v1/proxy/e.a.b/" + lab.AGENT_NAME + "mp4"
    hints = {"filename": lab.AGENT_NAME + "mp4", "notWebReady": True}
    direct = stream or {
        "url": url,
        "behaviorHints": {**hints, "proxyHeaders": {"request": lab.AGENT}},
    }

    def call(target, body=None, method=None, key="", timeout=90):
        if lab.PRIVATE_CONTENT in target:
            return {"streams": [direct] if secret else []}
        if "proxy" in target:
            return {"streams": [{"url": proxied, "behaviorHints": hints}]}
        return {"streams": [direct]}

    real = lab.fetch

    def fetch(target, method, headers):
        if target == proxied:  # le proxy envoie l'en-tête
            return real(url, method, {**headers, **lab.AGENT})
        return real(target, method, headers)

    monkeypatch.setattr(lab, "AGENT_URL", url)
    monkeypatch.setattr(lab, "call", call)
    monkeypatch.setattr(lab, "fetch", fetch)
    monkeypatch.setattr(
        lab,
        "aiostreams_streams",
        lambda proxied=False: "http://aio/proxy/stream" if proxied else "http://aio/stream",
    )


def test_delivered_headers_pass(monkeypatch, media):
    headers_with(monkeypatch, media)
    lab.headers()


def test_a_lost_header_exits_non_zero(monkeypatch, media):
    headers_with(
        monkeypatch,
        media,
        stream={
            "url": media + "/needs-agent/" + lab.AGENT_NAME + "mp4",
            "behaviorHints": {"filename": lab.AGENT_NAME + "mp4"},
        },
    )
    with pytest.raises(SystemExit):
        lab.headers()


def test_a_secret_source_offered_exits_non_zero(monkeypatch, media):
    headers_with(monkeypatch, media, secret=True)
    with pytest.raises(SystemExit):
        lab.headers()
