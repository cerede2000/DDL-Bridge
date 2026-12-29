"""Recette synthétique : l'incertitude et le verrou CAS survivent au processus."""

import asyncio
import time

from conftest import catalog_provider
from ddl_bridge.db.database import Database
from ddl_bridge.integrations.rdt import DeliveryService
from ddl_bridge.net.http import FetchError
from test_rdt import grab, only, rdt_settings, release


async def test_two_workers_one_post(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(bridge))
    service = bridge.services.delivery
    post = only(service).post_url
    # Une seconde connexion et un second service : aucun verrou asyncio partagé.
    db = Database(bridge.services.settings.data_dir / "ddl-bridge.sqlite")
    other = DeliveryService(db, service.client, service.links_for, refusal=service.refusal)
    try:
        # Force les deux workers à partir de la même génération, avant le POST.
        entered = 0
        ready = asyncio.Event()
        real = service.links_for

        async def links(*args):
            nonlocal entered
            entered += 1
            if entered == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), 5)
            return await real(*args)

        # Stabiliser l'identité avant le départ concurrent.
        item = await service.client.get_ddl(post)
        service._update(post, state="waiting_rdt", torrent_id=item.torrent_id)
        service.links_for = other.links_for = links
        await asyncio.gather(service.process(post), other.process(post))
        await other.process(post)
        assert len(rdt.link_posts) == 1
        assert service.get(post).send_state == "accepted"
        assert service.get(post).attempt_id
    finally:
        db.close()


async def test_lost_response_hold_and_regrab_no_replay(bridge_factory, tmp_path, rdt):
    provider = catalog_provider(tmp_path, [release()])
    settings = rdt_settings(rdt, rdt_poll_seconds=60)
    first = await bridge_factory([provider], **settings)
    rdt.add_file(await grab(first))
    s = first.services.delivery
    post = only(s).post_url
    posted = []

    async def lost(torrent_id, links):
        posted.append(torrent_id)
        raise FetchError("indéterminé")

    s.client.add_links = lost
    await s.process(post)
    s._update(post, post_attempted_at=time.time() - 3600, deadline_at=time.time() - 1)
    attempt = s.get(post).attempt_id
    s.expect(post, "default", s.get(post).release_id, "Film")
    second = await bridge_factory([provider], **settings)
    second.services.rdt.add_links = lost
    await second.services.delivery.process(post)
    assert posted == [s.get(post).torrent_id]
    assert s.get(post).send_state == "uncertain"
    assert s.get(post).attempt_id == attempt
    assert s.get(post).state == "waiting_user"
    # Réconciliation de la même tâche, sans aucun nouvel envoi.
    rdt.items[post]["downloads"] = [{"path": "fixture"}]
    await second.services.delivery.process(post)
    assert s.get(post).state == "submitted"
    assert len(posted) == 1


async def test_replaced_task_is_not_rearmed_after_ambiguous_post(bridge_factory, tmp_path, rdt):
    b = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(b))
    d = b.services.delivery
    post = only(d).post_url
    rdt.post_status = 500
    await d.process(post)
    # Une autre tâche : RDT les désigne par un GUID, seul accepté désormais.
    rdt.items[post]["torrentId"] = "00000000-0000-0000-0000-0000000000ff"
    await d.process(post)
    assert d.get(post).state == "failed"
    d.expect(post, "default", d.get(post).release_id, "Film")
    assert await d.process(post) == "failed"
    assert len(rdt.link_posts) == 1


async def test_provenance_records_actual_mirror(bridge_factory, tmp_path, rdt, monkeypatch):
    import json

    from ddl_bridge.sdk import Resolution, ResolutionState

    a = catalog_provider(tmp_path, [release()], "a")
    b = catalog_provider(tmp_path, [release(links=[{"url": "https://1fichier.com/?mirror"}])], "b")
    bridge = await bridge_factory([a, b], **rdt_settings(rdt))
    rdt.add_file(await grab(bridge))
    service = bridge.services.delivery
    primary = bridge.services.engine.load(only(service).release_id).release.provider

    async def blocked(*args):
        return Resolution(state=ResolutionState.INTERACTION_REQUIRED)

    monkeypatch.setattr(bridge.services.registry.get(primary).provider, "resolve", blocked)
    await service.process(only(service).post_url)
    row = only(service)
    assert row.state == "submitted"
    assert list(json.loads(row.selected_sources).values()) == ["b" if primary == "a" else "a"]
    assert len(rdt.link_posts) == 1


async def test_manual_resume_rechecks_not_confirms(bridge_factory, tmp_path, rdt, monkeypatch):
    from ddl_bridge.sdk import InteractionRequired, InteractionSignal

    b = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(b))
    d = b.services.delivery
    post = only(d).post_url
    instance = b.services.registry.get("catalogue")
    calls = []
    original = instance.provider.get_links

    async def blocked(rel):
        calls.append(rel.ref)
        raise InteractionRequired(
            InteractionSignal(stage="login", reason="human_verification", http_status=422)
        )

    monkeypatch.setattr(instance.provider, "get_links", blocked)
    assert await d.process(post) == "waiting_user"
    [row] = b.services.interactions.list()
    assert row["http_status"] == 422 and row["stage"] == "login"
    assert await d.process(post) == "waiting_user"
    assert len(calls) == 1
    fp = b.services.interaction_fingerprint(instance, "default")
    assert b.services.interactions.resume(row["id"], row["generation"], fp)
    assert not b.services.interactions.resume(row["id"], row["generation"], fp)
    # Une reprise sans résultat applicatif n'envoie rien.
    assert await d.process(post) == "waiting_user"
    assert not rdt.link_posts
    [new] = b.services.interactions.list()
    assert new["id"] != row["id"]
    monkeypatch.setattr(instance.provider, "get_links", original)
    assert b.services.interactions.resume(new["id"], new["generation"], fp)
    assert await d.process(post) == "submitted"
    assert len(rdt.link_posts) == 1
    assert b.services.interactions.list() == []
    assert not b.services.interactions.resume(new["id"], new["generation"], fp)


async def test_cancel_interaction_is_final_for_same_grab(
    bridge_factory, tmp_path, rdt, monkeypatch
):
    from ddl_bridge.sdk import InteractionRequired, InteractionSignal

    b = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(b))
    d = b.services.delivery
    post = only(d).post_url
    instance = b.services.registry.get("catalogue")

    async def blocked(rel):
        raise InteractionRequired(
            InteractionSignal(stage="links", reason="human_verification", http_status=422)
        )

    monkeypatch.setattr(instance.provider, "get_links", blocked)
    await d.process(post)
    [row] = b.services.interactions.list()
    key = {"X-Api-Key": "admin-key"}
    body = {"id": row["id"], "generation": row["generation"]}
    # L'API admin est authentifiée et refusera une demande tardive.
    assert (await b.client.post("/admin/api/interactions/cancel", json=body)).status_code == 401
    assert (
        await b.client.post("/admin/api/interactions/cancel", json=body, headers=key)
    ).status_code == 200
    assert (
        await b.client.post("/admin/api/interactions/resume", json=body, headers=key)
    ).status_code == 409
    d.expect(post, "default", d.get(post).release_id, "Film")
    assert await d.process(post) == "failed"
    assert not rdt.link_posts


def test_migration_of_uncertain_legacy_delivery(tmp_path):
    import sqlite3

    from ddl_bridge.db.database import MIGRATIONS

    path = tmp_path / "migrated.sqlite"
    with sqlite3.connect(path) as old:
        old.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY)")
        for script in sorted(MIGRATIONS.glob("*.sql")):
            version = int(script.name[:4])
            if version > 7:
                break
            old.executescript(script.read_text())
            old.execute("INSERT INTO schema_migrations VALUES (?)", (version,))
        old.execute(
            "INSERT INTO deliveries (post_url,profile,release_id,title,state, "
            "next_attempt_at,deadline_at,created_at,updated_at,post_attempted_at,post_attempts) "
            "VALUES ('http://bridge/release','default','r','Fixture','waiting_rdt',0,1,0,0,1,1)"
        )
    db = Database(path)
    try:
        row = db.fetchone("SELECT send_state,post_attempts,post_url FROM deliveries")
        assert tuple(row) == ("uncertain", 1, "http://bridge/release")
        assert db.count("SELECT COUNT(*) FROM schema_migrations") == 10
    finally:
        db.close()
