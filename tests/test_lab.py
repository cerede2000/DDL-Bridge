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


def stub(monkeypatch, tasks, delivered: int = 2, states=("submitted", "submitted")):
    logs = "INFO ddl_bridge.rdt liens remis à RDT (1)\n" * delivered
    diagnostics = {"deliveries": [{"state": s, "release": f"r{i}"} for i, s in enumerate(states)]}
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


def aiostreams_with(monkeypatch, streams):
    def call(url, body=None, method=None, key="", timeout=90):
        if url.endswith("/api/v1/user"):
            return {"data": {"uuid": "u", "encryptedPassword": "p"}}
        return {"streams": streams} if "/stream/" in url else {"success": True}

    monkeypatch.setattr(lab, "call", call)


def test_no_stream_exits_non_zero(monkeypatch):
    aiostreams_with(monkeypatch, [])
    with pytest.raises(SystemExit):
        lab.aiostreams()


def test_playable_stream_is_really_read(monkeypatch, media):
    aiostreams_with(monkeypatch, [{"name": "x", "url": f"{media}/media/demo.mp4"}])
    lab.aiostreams()


@pytest.mark.parametrize("path", ["/status/404", "/no-range", "/page"])
def test_unplayable_stream_exits_non_zero(monkeypatch, media, path):
    aiostreams_with(monkeypatch, [{"name": "x", "url": media + path}])
    with pytest.raises(SystemExit):
        lab.aiostreams()
