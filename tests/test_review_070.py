"""Revue indépendante de la 0.7.0 : un essai par défaut signalé."""

from __future__ import annotations

import asyncio

from test_capabilities import clock, native, service  # noqa: F401
from test_rdt import catalog_provider, rdt_settings, release
from test_stream import LINK, build, debrid, film, offer  # noqa: F401

# -- M7 : un déblocage lent ne retient pas le rechargement de la configuration ---


async def test_a_slow_unlock_does_not_hold_the_configuration(build, monkeypatch):  # noqa: F811
    bridge = await build()
    url = await offer(bridge)
    release_it, started = asyncio.Event(), asyncio.Event()
    unlock = bridge.services.stream.unlock

    async def slow(link):
        started.set()
        await release_it.wait()
        return await unlock(link)

    monkeypatch.setattr(bridge.services.stream, "unlock", slow)
    playing = asyncio.create_task(bridge.client.get(url))
    await asyncio.wait_for(started.wait(), 5)

    async def reload():
        async with bridge.services.configuration.write():
            pass

    await asyncio.wait_for(reload(), 2)
    release_it.set()
    assert (await playing).status_code == 302


# -- L2 : un profil retiré rend le lien de lecture inutilisable ------------------


async def test_a_removed_profile_stops_the_reading(build, debrid, monkeypatch):  # noqa: F811
    bridge = await build()
    url = await offer(bridge)
    assert (await bridge.client.get(url)).status_code == 302
    monkeypatch.setattr(bridge.services, "profiles", {})
    assert (await bridge.client.get(url)).status_code == 404


# -- M2 : une source de lecture seule ne fournit rien à RDT -----------------------


async def test_a_stream_only_source_never_feeds_rdt(bridge_factory, tmp_path, rdt):
    name = "Film.2020.FRENCH.1080p.WEB-DL-GRP"
    dead = release(name=name, links=[{"url": "https://hebergeur-inconnu.invalid/f"}])
    lent = release(name=name, links=[{"url": "https://rapidgator.net/file/abc/Film.mkv"}])
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, [dead], name="telechargement"),
            catalog_provider(tmp_path, [lent], name="lecture"),
        ],
        **rdt_settings(rdt),
    )
    instance = bridge.services.registry.instances["lecture"]
    instance.manifest = instance.manifest.model_copy(
        update={"capabilities": frozenset({"search", "links", "stream"})}
    )
    await bridge.streams("tt0000001")  # la release de lecture est connue
    ids = [
        row["id"]
        for row in bridge.services.db.fetchall(
            "SELECT id FROM releases WHERE provider = 'telechargement'"
        )
    ]
    (ident,) = ids
    stored = bridge.services.engine.load(ident)
    profile = bridge.services.profiles.get("default")
    members = bridge.services.siblings(stored, profile)
    assert [m.release.provider for m in members] == ["telechargement"]
    links, _ = await bridge.services.links_for(ident, "default")
    assert links == []


# -- M3 : un autre débrideur ne garde pas les hébergeurs de l'ancien --------------


async def test_native_listing_failure_drops_the_previous_debrid(service, rdt):  # noqa: F811
    rdt.capabilities = native()
    assert (await service.refresh()).provider == "alldebrid"
    rdt.capabilities = native(provider="TorBox", status="discovery_unsupported", hosters=[])
    rdt.replies["/v1/api/webdl/hosters"] = (500, b"panne", {})
    found = await service.refresh()
    assert found.provider == "torbox" and not found.domains
