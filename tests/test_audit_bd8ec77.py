"""Régressions de l'audit externe du commit bd8ec77 : expiration d'un verdict en
cache et identité du fichier portée par un lien ``/play``.

Les tests d'anomalie ont d'abord été exécutés contre bd8ec77, où ils échouent ;
les autres sont des garde-fous pour le renouvellement légitime d'un lien.
"""

from __future__ import annotations

import time

import pytest

from conftest import catalog_provider
from ddl_bridge.resolve import pipeline
from ddl_bridge.sdk import Resolution, ResolutionState
from test_audit_00f212e import FILM, film, path_of, playable

SHOW = "Show.S01.FRENCH.720p.WEB-DL-GRP"
E01 = "Show.S01E01.720p.mp4"
E02 = "Show.S01E02.720p.mp4"


async def known_id(bridge) -> str:
    await bridge.streams("tt0000001")
    return bridge.services.db.fetchone("SELECT id FROM releases")["id"]


async def resolved(bridge, release_id):
    """Le verdict du premier lien, comme une lecture le demande."""
    item = bridge.services.engine.load(release_id)
    (candidate,) = await bridge.services.resolver.candidates(item)
    return await bridge.services.resolver.resolve(item, candidate)


# -- Expiration d'un verdict en cache -----------------------------------------


async def test_shortened_expiry_after_restart(bridge_factory, tmp_path, media):
    url = f"{media}/media/film.mp4"
    catalog = catalog_provider(tmp_path, [film([playable(url)])])
    first = await bridge_factory([catalog])
    (stream,) = await first.streams("tt0000001")
    assert (await first.client.get(path_of(stream["url"]))).status_code == 302

    catalog_provider(tmp_path, [film([playable(url, expires_at=time.time() - 10)])])
    second = await bridge_factory([catalog])
    assert (await second.client.get(path_of(stream["url"]))).status_code == 404
    assert await second.streams("tt0000001") == []


async def test_shortened_expiry_replaces_the_cached_one(bridge_factory, tmp_path, media):
    url = f"{media}/media/film.mp4"
    catalog = catalog_provider(tmp_path, [film([playable(url)])])
    first = await bridge_factory([catalog])
    release_id = await known_id(first)
    await resolved(first, release_id)

    soon = time.time() + 120
    catalog_provider(tmp_path, [film([playable(url, expires_at=soon)])])
    second = await bridge_factory([catalog])
    assert (await resolved(second, release_id)).expires_at == soon


async def test_expired_verdict_is_never_served_from_cache(
    bridge_factory, tmp_path, media, monkeypatch
):
    catalog = catalog_provider(tmp_path, [film([playable(f"{media}/media/film.mp4")])])
    bridge = await bridge_factory([catalog])
    release_id = await known_id(bridge)
    assert (await resolved(bridge, release_id)).state == ResolutionState.PLAYABLE_HTTP
    # Une ligne de cache qui survivrait à l'expiration du lien.
    bridge.services.db.execute("UPDATE resolutions SET expires_at = ?", (time.time() + 10**6,))
    later = time.time() + 7200
    monkeypatch.setattr(pipeline.time, "time", lambda: later)
    assert (await resolved(bridge, release_id)).state == ResolutionState.EXPIRED


async def test_link_expiry_bounds_a_provider_verdict(bridge_factory, tmp_path, media):
    url = f"{media}/media/film.mp4"
    soon = time.time() + 300
    catalog = catalog_provider(tmp_path, [film([playable(url, expires_at=soon)])])
    bridge = await bridge_factory([catalog])
    release_id = await known_id(bridge)
    bridge.services.db.execute("DELETE FROM resolutions")

    async def verdict(release, candidate):
        return Resolution(state=ResolutionState.PLAYABLE_HTTP, url=url)  # sans expiration

    bridge.services.registry.enabled()[0].provider.resolve = verdict
    assert (await resolved(bridge, release_id)).expires_at == soon


# -- Identité du fichier portée par /play -------------------------------------


def episode(media: str, size: int, name: str, token: int = 1, **extra) -> dict:
    return playable(f"{media}/sized/{size}/{name}?t={token}", **extra)


def pack(links) -> dict:
    return film(links, name=SHOW, ident="pack")


async def first_episode(bridge_factory, tmp_path, links):
    bridge = await bridge_factory([catalog_provider(tmp_path, [pack(links)])])
    (stream,) = await bridge.streams("tt0000001:1:1", kind="series")
    return bridge, path_of(stream["url"])


def renew(bridge, tmp_path, links) -> None:
    catalog_provider(tmp_path, [pack(links)])
    bridge.services.resolver._links.clear()


def renamed(play: str, filename: str) -> str:
    return play.rsplit("/", 1)[0] + "/" + filename


async def location(bridge, play: str) -> str:
    response = await bridge.client.get(play)
    return response.headers["location"] if response.status_code == 302 else ""


async def test_renewal_keeps_the_signed_episode(bridge_factory, tmp_path, media):
    links = [episode(media, 5000, E01), episode(media, 6000, E02)]
    bridge, play = await first_episode(bridge_factory, tmp_path, links)
    renew(bridge, tmp_path, [episode(media, 5000, E01, 2), episode(media, 6000, E02, 2)])
    assert (await location(bridge, play)).endswith(f"{E01}?t=2")
    # Le nom écrit dans l'adresse n'est pas signé : il ne choisit pas le fichier.
    assert E02 not in await location(bridge, renamed(play, E02))


async def test_renewal_never_falls_back_to_another_episode(bridge_factory, tmp_path, media):
    links = [episode(media, 5000, E01), episode(media, 6000, E02)]
    bridge, play = await first_episode(bridge_factory, tmp_path, links)
    renew(bridge, tmp_path, [episode(media, 6000, E02, 2)])
    for name in (E01, E02):
        assert await location(bridge, renamed(play, name)) == ""


async def test_same_address_another_episode_is_refused(bridge_factory, tmp_path, media):
    link = playable(f"{media}/sized/5000/video.mp4", filename=E01)
    bridge, play = await first_episode(bridge_factory, tmp_path, [link])
    renew(bridge, tmp_path, [{**link, "filename": E02}])
    assert await location(bridge, play) == ""


async def test_destination_naming_another_episode_is_refused(bridge_factory, tmp_path, media):
    link = playable(f"{media}/sized/5000/video.mp4", filename=E01)
    bridge, play = await first_episode(bridge_factory, tmp_path, [link])

    async def elsewhere(item, candidate, **kwargs):
        return Resolution(state=ResolutionState.PLAYABLE_HTTP, url=f"{media}/sized/6000/{E02}")

    bridge.services.resolver.resolve = elsewhere
    assert await location(bridge, play) == ""


@pytest.mark.parametrize("path", ["sized/5000/b/film.mp4", "sized/5000/film.mp4?sig=neuf"])
async def test_legitimate_renewal_keeps_playing(bridge_factory, tmp_path, media, path):
    entry = film([playable(f"{media}/sized/5000/a.mp4", filename="film.mp4", package="a")])
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    (stream,) = await bridge.streams("tt0000001")
    # Nouvelle adresse, voire autre miroir du même fichier.
    path = path.replace("b/film.mp4", "film.mp4?miroir=b")
    renewed = playable(f"{media}/{path}", filename="film.mp4", package="b")
    catalog_provider(tmp_path, [film([renewed])])
    bridge.services.resolver._links.clear()
    assert await location(bridge, path_of(stream["url"]))


async def test_renewal_with_another_file_name_is_refused(bridge_factory, tmp_path, media):
    entry = film([playable(f"{media}/sized/5000/a.mp4", filename=f"{FILM}.mp4")])
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    (stream,) = await bridge.streams("tt0000001")
    other = playable(f"{media}/sized/6000/a.mp4", filename=f"{FILM}-CD2.mp4")
    catalog_provider(tmp_path, [film([other])])
    bridge.services.resolver._links.clear()
    assert await location(bridge, renamed(path_of(stream["url"]), f"{FILM}-CD2.mp4")) == ""
