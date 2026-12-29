"""Lecture stricte de RDT (AUD-02), reconnexions regroupées (AUD-08) et
mémoire libérée (AUD-09)."""

from __future__ import annotations

import asyncio

import pytest

from conftest import catalog_provider
from ddl_bridge.integrations.rdt import DdlItem, RdtClient, RdtError
from test_rdt import grab, only, process, rdt_settings, release

TASK = "00000000-0000-0000-0000-000000000001"

# Réponses que le type d'un seul champ rend ambiguës : aucune ne doit nourrir.
MISTYPED = {
    "erreur_faux": {"error": False},
    "erreur_zero": {"error": 0},
    "erreur_objet": {"error": {}},
    "terminee_zero": {"completed": 0},
    "terminee_faux": {"completed": False},
    "terminee_vide": {"completed": ""},
    "compteur_booleen": {"downloadsCount": False},
    "compteur_texte": {"downloadsCount": "0"},
    "compteur_negatif": {"downloadsCount": -1},
    "telechargements_null": {"downloads": None},
    "telechargements_objet": {"downloads": {}},
    "telechargement_etranger": {
        "downloads": [{"torrentId": "00000000-0000-0000-0000-00000000ffff"}],
        "downloadsCount": 1,
    },
    "telechargement_non_objet": {"downloads": ["x"], "downloadsCount": 1},
    "debrideur_texte": {"rdStatus": "99"},
    "debrideur_booleen": {"rdStatus": True},
    "statut_null": {"statusText": None},
    "fichier_texte": {"isFile": "false"},
    "fichier_absent": {"omit": ["isFile"]},
    "categorie_nombre": {"category": 3},
    "erreur_absente": {"omit": ["error"]},
    "terminee_absente": {"omit": ["completed"]},
}

UNIDENTIFIED = {
    "identifiant_nombre": {"torrentId": 1},
    "identifiant_non_guid": {"torrentId": "abc"},
    "url_nombre": {"postUrl": 12},
    "type_texte": {"type": "2"},
    "type_booleen": {"type": True},
}


async def emitted(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [release()])], **rdt_settings(rdt, rdt_poll_seconds=60)
    )
    rdt.add_file(await grab(bridge))
    (task,) = rdt.items.values()
    return bridge, task


@pytest.mark.parametrize("case", MISTYPED)
async def test_mistyped_answer_never_authorizes_delivery(bridge_factory, tmp_path, rdt, case):
    bridge, task = await emitted(bridge_factory, tmp_path, rdt)
    task.update(MISTYPED[case])
    state = await process(bridge)
    assert rdt.link_posts == []
    assert state in ("pending", "waiting_rdt")
    assert only(bridge.services.delivery).detail == "reponse_rdt_incomplete"


@pytest.mark.parametrize("case", UNIDENTIFIED)
async def test_unidentified_answer_is_retried_later(bridge_factory, tmp_path, rdt, case):
    """Sans identité lisible, rien n'est envoyé ni abandonné."""
    bridge, task = await emitted(bridge_factory, tmp_path, rdt)
    good = dict(task)
    task.update(UNIDENTIFIED[case])
    state = await process(bridge)
    assert rdt.link_posts == []
    assert state == "pending"
    assert only(bridge.services.delivery).detail == "rdt_indisponible:RdtError"
    task.clear()
    task.update(good)
    assert await process(bridge) == "submitted"
    assert len(rdt.link_posts) == 1


async def test_unknown_fields_are_ignored(bridge_factory, tmp_path, rdt):
    bridge, task = await emitted(bridge_factory, tmp_path, rdt)
    task.update({"filesCount": 0, "futureField": {"a": [1]}, "rdStatus": None})
    assert await process(bridge) == "submitted"


@pytest.mark.parametrize("value", [[], "texte", None, 4])
def test_answer_must_be_an_object(value):
    with pytest.raises(RdtError):
        DdlItem.parse(value)


@pytest.mark.parametrize("body", [b"<html>login</html>", b'{"torrentId": "autre"}', b"[]", b""])
async def test_unconfirmed_post_stays_uncertain(bridge_factory, tmp_path, rdt, body):
    """Un 200 qui ne désigne pas la tâche ne prouve pas la réception."""
    bridge, _ = await emitted(bridge_factory, tmp_path, rdt)
    rdt.post_body = body
    rdt.ignore_post = True  # la page d'un intermédiaire : RDT n'a rien reçu
    state = await process(bridge)
    assert state == "waiting_rdt"
    assert only(bridge.services.delivery).send_state == "uncertain"
    assert len(rdt.link_posts) == 1
    await process(bridge)
    assert len(rdt.link_posts) == 1  # jamais rejoué à l'aveugle


async def test_concurrent_refusals_share_one_login(rdt):
    rdt.items["http://x/1"] = {
        "torrentId": TASK,
        "type": 2,
        "postUrl": "http://x/1",
        "category": "radarr",
        "downloads": [],
        "completed": None,
        "error": None,
    }
    client = RdtClient(rdt.url, "bridge", "secret-rdt")
    try:
        results = await asyncio.gather(*(client.get_ddl("http://x/1") for _ in range(12)))
        assert all(item and item.torrent_id == TASK for item in results)
        assert rdt.logins == 1
        rdt.sessions.clear()  # session expirée : une seule nouvelle
        await asyncio.gather(*(client.get_ddl("http://x/1") for _ in range(12)))
        assert rdt.logins == 2
    finally:
        await client.close()


async def test_refused_login_is_not_repeated_by_each_waiter(rdt):
    client = RdtClient(rdt.url, "bridge", "mauvais")
    try:
        results = await asyncio.gather(
            *(client.get_ddl("http://x/1") for _ in range(12)), return_exceptions=True
        )
        assert all(isinstance(r, RdtError) for r in results)
        assert rdt.calls.count("POST /Api/Authentication/Login") == 1
    finally:
        await client.close()


async def test_close_cancels_a_pending_login(rdt):
    client = RdtClient(rdt.url, "bridge", "secret-rdt")
    started, never = asyncio.Event(), asyncio.Event()

    async def slow() -> None:
        started.set()
        await never.wait()

    client.login = slow  # type: ignore[method-assign]
    waiter = asyncio.create_task(client.get_ddl("http://x/1"))
    await started.wait()
    await client.close()
    assert client._renewal.cancelled()
    assert isinstance((await asyncio.gather(waiter, return_exceptions=True))[0], BaseException)


async def test_locks_are_released_after_processing(bridge_factory, tmp_path, rdt):
    bridge, _ = await emitted(bridge_factory, tmp_path, rdt)
    service = bridge.services.delivery
    post_url = only(service).post_url
    await asyncio.gather(service.process(post_url), service.process(post_url))
    assert len(rdt.link_posts) == 1
    assert service._locks == {}
    assert await service.process("http://inconnue/releases/default/x") == "inconnu"
    assert service._locks == {}


async def test_lock_is_released_after_a_cancelled_processing(bridge_factory, tmp_path, rdt):
    bridge, _ = await emitted(bridge_factory, tmp_path, rdt)
    service = bridge.services.delivery
    post_url = only(service).post_url
    async with service._serialized(post_url):
        waiting = asyncio.create_task(service.process(post_url))
        await asyncio.sleep(0.05)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
    assert service._locks == {}
