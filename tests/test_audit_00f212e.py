"""Régressions de l'audit externe du commit 00f212e (quatre anomalies P1).

Chaque test d'anomalie a d'abord été exécuté contre 00f212e, où il échoue ; les
autres sont des garde-fous contre les faux refus.
"""

from __future__ import annotations

import logging
import time

import pytest
import yaml

from conftest import catalog_provider
from ddl_bridge.net import safety
from ddl_bridge.profiles import Profile
from ddl_bridge.providers.builtin.common import release_from_name
from ddl_bridge.sdk import Media, contradiction
from ddl_bridge.sdk.contracts import PLAYABLE_STATES
from test_audit import movie_query, series_query
from test_rdt import grab, only, process, rdt_settings, release

TOKEN = "stremio-token-0123456789"
FILM = "Film.2020.FRENCH.1080p.WEB-DL-GRP"
HOSTER = "https://1fichier.com/?"


def film(links, name: str = FILM, ident: str = "film", **extra) -> dict:
    return {"id": ident, "name": name, "imdb_id": "tt0000001", "links": links, **extra}


def playable(url: str, **extra) -> dict:
    """Lien direct temporaire : la lecture passe par /play."""
    return {"url": url, "expires_at": time.time() + 3600, **extra}


def path_of(url: str) -> str:
    return url.replace("http://bridge.test", "")


async def movie_ids(bridge) -> list[str]:
    items = await bridge.items(t="movie", imdbid="tt0000001")
    return [i.findtext("guid").removeprefix("ddlb-") for i in items]


async def usable(bridge) -> bool:
    """La résolution (cache compris) propose-t-elle encore un flux ?"""
    (release_id,) = await movie_or_stored(bridge)
    item = bridge.services.engine.load(release_id)
    result = await bridge.services.resolver.qualify([item], PLAYABLE_STATES)
    return result.usable


async def movie_or_stored(bridge) -> list[str]:
    rows = bridge.services.db.fetchall("SELECT id FROM releases")
    if not rows:
        await bridge.streams("tt0000001")
        rows = bridge.services.db.fetchall("SELECT id FROM releases")
    return [row["id"] for row in rows]


# -- P1-01 : cache de résolution ---------------------------------------------


async def test_revoked_private_destination_after_restart(bridge_factory, tmp_path, media):
    entry = film([playable(f"{media}/media/film.mp4")])
    first = await bridge_factory([catalog_provider(tmp_path, [entry])])
    (stream,) = await first.streams("tt0000001")
    assert (await first.client.get(path_of(stream["url"]))).status_code == 302

    second = await bridge_factory([catalog_provider(tmp_path, [entry], private_hosts=[])])
    assert await second.streams("tt0000001") == []
    assert (await second.client.get(path_of(stream["url"]))).status_code == 404


async def test_changed_headers_are_checked_again(bridge_factory, tmp_path, media):
    link = {"url": f"{media}/private/film.mp4", "headers": {"Authorization": "Bearer media-secret"}}
    first = await bridge_factory([catalog_provider(tmp_path, [film([link])])])
    assert await usable(first)
    link["headers"] = {"Authorization": "Bearer revoque"}
    second = await bridge_factory([catalog_provider(tmp_path, [film([link])])])
    assert not await usable(second)


@pytest.mark.parametrize(
    "change",
    [
        {"mediaflow_url": "http://mediaflow:8888", "mediaflow_api_password": "p"},
        {"rdt_supported_hosters": ("autre.example",)},
        {"flaresolverr_enabled": True, "flaresolverr_allowed_hosts": ("example.org",)},
    ],
)
async def test_resolution_settings_change_is_checked_again(bridge_factory, tmp_path, media, change):
    entry = film([playable(f"{media}/media/film.mp4")])
    first = await bridge_factory([catalog_provider(tmp_path, [entry])])
    assert await usable(first)
    hits = len(_hits())
    second = await bridge_factory([catalog_provider(tmp_path, [entry])], **change)
    assert await usable(second)
    assert len(_hits()) > hits


def _hits() -> list:
    from ddl_bridge.testing import media_server

    return media_server.Handler.hits


async def test_unchanged_configuration_keeps_the_cache(bridge_factory, tmp_path, media):
    entry = film([playable(f"{media}/media/film.mp4")])
    first = await bridge_factory([catalog_provider(tmp_path, [entry])])
    assert await usable(first)
    hits = len(_hits())
    second = await bridge_factory([catalog_provider(tmp_path, [entry])])
    assert await usable(second)
    assert len(_hits()) == hits


async def test_cached_destination_is_checked_again(bridge_factory, tmp_path, media, monkeypatch):
    address = {"media.test": "127.0.0.1"}
    real = safety.resolve_host

    async def resolve_host(host, port):
        return [address[host]] if host in address else await real(host, port)

    monkeypatch.setattr(safety, "resolve_host", resolve_host)
    url = media.replace("127.0.0.1", "media.test") + "/media/film.mp4"
    catalog = catalog_provider(tmp_path, [film([playable(url)])], private_hosts=["media.test"])
    bridge = await bridge_factory([catalog])
    (stream,) = await bridge.streams("tt0000001")
    address["media.test"] = "169.254.169.254"  # le nom désigne désormais les métadonnées
    await bridge.services.resolver.close()
    bridge.services.resolver._probes.clear()
    assert await bridge.streams("tt0000001") == []
    assert (await bridge.client.get(path_of(stream["url"]))).status_code == 404


# -- P1-02 : profil supprimé -------------------------------------------------


def profiles(tmp_path, **values) -> None:
    path = tmp_path / "config" / "profiles.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"profiles": values}), encoding="utf-8")


async def test_removed_profile_never_delivers(bridge_factory, tmp_path, rdt):
    catalog = catalog_provider(tmp_path, [release()])
    settings = rdt_settings(rdt, rdt_poll_seconds=60)
    profiles(tmp_path, arr={"resolutions": ["1080p"]})
    first = await bridge_factory([catalog], **settings)
    (item,) = await first.items(t="movie", imdbid="tt0000001")
    nzb = await grab(first)

    profiles(tmp_path)  # « arr » supprimé, puis redémarrage
    second = await bridge_factory([catalog], **settings)
    rdt.add_file(nzb)
    assert await process(second) == "failed"
    assert only(second.services.delivery).detail == "profil_supprime"
    assert rdt.link_posts == []

    assert (await second.nzb(item)).status_code == 404  # ancien lien NZB
    assert only(second.services.delivery).state == "failed"
    release_id = only(second.services.delivery).release_id
    manual = await second.client.get(
        f"/diagnostics/releases/{release_id}/links", headers={"x-api-key": "admin-key"}
    )
    assert manual.status_code == 410
    assert "1fichier" not in manual.text


async def test_removed_stremio_profile_closes_its_play_links(bridge_factory, tmp_path, media):
    catalog = catalog_provider(tmp_path, [film([playable(f"{media}/media/film.mp4")])])
    profiles(tmp_path, salon={})
    first = await bridge_factory([catalog])
    token = first.services.tokens.create("salon")
    (stream,) = await first.streams("tt0000001", token=token)
    profiles(tmp_path)
    second = await bridge_factory([catalog])
    assert (await second.client.get(path_of(stream["url"]))).status_code == 404
    assert (await second.client.get(f"/{token}/manifest.json")).status_code == 404


# -- P1-03 : identité du média -----------------------------------------------

LEGITIMATE = {
    "identique": (FILM, f"{FILM}.mkv"),
    "opaque": (FILM, "a8Kd93hfQx2.mkv"),
    "generique": (FILM, "video_1080p_x264.mp4"),
    "identifiant": (FILM, "3f9a8c1b2d44.1080p.WEB-DL.mkv"),
    "site_entre_crochets": (FILM, f"[ www.site.com ] {FILM}.mkv"),
    "site_en_prefixe": (FILM, f"www.site.to - {FILM}.mkv"),
    "trait_d_union": ("Spider-Man.2020.1080p", "Spiderman.2020.1080p.mkv"),
    "chiffres_romains": ("Rocky.II.1979.1080p", "Rocky.2.1979.1080p.mkv"),
    "article": ("The.Matrix.1999.1080p", "Matrix.1999.1080p.mkv"),
    "edition_longue": (FILM, "Film.Extended.2020.FRENCH.1080p.WEB-DL-GRP.mkv"),
    "sous_titre": ("Dune.2021.1080p", "Dune.Part.One.2021.1080p.mkv"),
    "accents": ("Amelie.2001.1080p", "Amélie.2001.1080p.mkv"),
    "et": ("Lilo.et.Stitch.2002.1080p", "Lilo.&.Stitch.2002.1080p.mkv"),
    "titre_d_episode": ("Show.S01E01.720p.WEB-DL", "Show.S01E01.Le.Pilote.720p.WEB-DL.mkv"),
    "annee_dans_le_titre": ("Blade.Runner.2049.2017.1080p", "Blade.Runner.2049.2017.1080p.mkv"),
}
DIFFERENT = {
    "audit": (FILM, "AutreFilm.2020.FRENCH.1080p.WEB-DL-GRP.mkv"),
    "mot_ajoute_devant": (FILM, "Un.Autre.Film.2020.FRENCH.1080p.WEB-DL-GRP.mkv"),
    "suite": (FILM, "Film.2.2020.FRENCH.1080p.WEB-DL-GRP.mkv"),
    "autre_suite": ("Rocky.II.1979.1080p", "Rocky.III.1979.1080p.mkv"),
    "autre_volet": (
        "Star.Wars.The.Last.Jedi.2019.1080p",
        "Star.Wars.The.Rise.of.Skywalker.2019.1080p.mkv",
    ),
    "autre_serie": ("Show.S01E01.720p.WEB-DL", "Autre.Serie.S01E01.720p.WEB-DL.mkv"),
    "identifiant_imdb": (FILM, "Film.2020.FRENCH.1080p.WEB-DL.tt7654321-GRP.mkv"),
}


@pytest.mark.parametrize("case", LEGITIMATE)
def test_legitimate_variations_are_accepted(case):
    name, filename = LEGITIMATE[case]
    assert contradiction(release_from_name("a", name), filename) == ""


@pytest.mark.parametrize("case", DIFFERENT)
def test_another_work_is_refused(case):
    name, filename = DIFFERENT[case]
    assert contradiction(release_from_name("a", name, imdb_id="tt0000001"), filename)


async def test_link_to_another_film_is_not_delivered(bridge_factory, tmp_path):
    link = {"url": HOSTER + "x", "filename": "AutreFilm.2020.FRENCH.1080p.WEB-DL-GRP.mkv"}
    bridge = await bridge_factory([catalog_provider(tmp_path, [film([link])])])
    assert await movie_ids(bridge) == []


HOWL = "Howls.Moving.Castle.2004.FRENCH.1080p.WEB-DL-GRP.mkv"
CASTLE = "Le.Chateau.Ambulant.2004.FRENCH.1080p.WEB-DL-GRP"


async def test_translated_title_known_from_metadata(bridge_factory, tmp_path, monkeypatch):
    link = {"url": HOSTER + "x", "filename": HOWL}
    bridge = await bridge_factory([catalog_provider(tmp_path, [film([link], name=CASTLE)])])

    async def resolve(media_type, imdb_id, tmdb_id):
        titles = ("Howl's Moving Castle", "Le Château ambulant")
        return Media(type=media_type, imdb_id=imdb_id, title=titles[0], titles=titles, year=2004)

    monkeypatch.setattr(bridge.services.metadata, "resolve", resolve)
    assert len(await movie_ids(bridge)) == 1


async def test_translated_title_declared_by_the_source(bridge_factory, tmp_path):
    link = {"url": HOSTER + "x", "filename": HOWL}
    entry = film([link], name=CASTLE, aliases=["Howl's Moving Castle"])
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    assert len(await movie_ids(bridge)) == 1


# -- P1-04 : substitution d'une édition --------------------------------------


def hoster_film(link: str, size="1.2 GB", **extra) -> dict:
    return film([{"url": HOSTER + link}], size=size, **extra)


async def known(bridge_factory, tmp_path, entry, **settings):
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])], **settings)
    (release_id,) = await movie_ids(bridge)
    return bridge, release_id


async def test_substituted_file_is_refused(bridge_factory, tmp_path):
    bridge, old = await known(bridge_factory, tmp_path, hoster_film("A"))
    (item,) = await bridge.items(t="movie", imdbid="tt0000001")
    catalog_provider(tmp_path, [hoster_film("B", size="4 GB")])
    assert await bridge.services.links_for(old, "default") == ([], "fichier_substitue")
    assert (await bridge.nzb(item)).status_code in (404, 410)
    (new,) = await movie_ids(bridge)  # une nouvelle recherche propose le nouveau fichier
    assert new != old
    assert await bridge.services.links_for(new, "default") == ([HOSTER + "B"], "")
    assert (await bridge.services.links_for(old, "default"))[0] == []


async def test_substitution_seen_by_a_search_first(bridge_factory, tmp_path):
    bridge, old = await known(bridge_factory, tmp_path, hoster_film("A"))
    catalog_provider(tmp_path, [hoster_film("B", size="4 GB")])
    bridge.services.db.execute("DELETE FROM provider_cache")
    (new,) = await movie_ids(bridge)
    assert new != old
    assert (await bridge.services.links_for(old, "default"))[0] == []


async def test_substituted_file_never_reaches_rdt(bridge_factory, tmp_path, rdt):
    settings = rdt_settings(rdt, rdt_poll_seconds=60)
    entry = release(size="1.2 GB")
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])], **settings)
    rdt.add_file(await grab(bridge))
    catalog_provider(tmp_path, [release(size="4 GB", links=[{"url": HOSTER + "B"}])])
    assert await process(bridge) == "failed"
    assert only(bridge.services.delivery).detail == "fichier_substitue"
    assert rdt.link_posts == []


async def test_substituted_link_size_is_refused(bridge_factory, tmp_path):
    entry = film([{"url": HOSTER + "A", "size": 1_200_000_000}])
    bridge, old = await known(bridge_factory, tmp_path, entry)
    catalog_provider(tmp_path, [film([{"url": HOSTER + "B", "size": 4_000_000_000}])])
    assert await bridge.services.links_for(old, "default") == ([], "fichier_substitue")


async def test_substituted_media_without_declared_size(bridge_factory, tmp_path, media):
    entry = film([playable(f"{media}/sized/5000/film.mp4", filename="film.mp4")])
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    (stream,) = await bridge.streams("tt0000001")
    assert (await bridge.client.get(path_of(stream["url"]))).status_code == 302
    replaced = film([playable(f"{media}/sized/90000/film.mp4", filename="film.mp4")])
    catalog_provider(tmp_path, [replaced])
    bridge.services.resolver._links.clear()
    bridge.services.db.execute("DELETE FROM resolutions")  # vérification arrivée à échéance
    assert (await bridge.client.get(path_of(stream["url"]))).status_code == 404


async def test_renewed_url_keeps_playing(bridge_factory, tmp_path, media):
    entry = film([playable(f"{media}/sized/5000/a.mp4", filename="film.mp4")])
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    (stream,) = await bridge.streams("tt0000001")
    assert (await bridge.client.get(path_of(stream["url"]))).status_code == 302
    renewed = film([playable(f"{media}/sized/5000/b.mp4", filename="film.mp4")])
    catalog_provider(tmp_path, [renewed])
    bridge.services.resolver._links.clear()
    response = await bridge.client.get(path_of(stream["url"]))
    assert response.status_code == 302
    assert response.headers["location"].endswith("/b.mp4")


SAME_CONTENT = {
    "url_renouvelee": hoster_film("A-nouveau-jeton"),
    "autre_miroir": film([{"url": "https://rapidgator.net/file/z"}], size="1.2 GB"),
    "taille_arrondie": hoster_film("A", size="1.21 GB"),
    "date_corrigee": hoster_film("A", published="2026-12-02T00:00:00+00:00"),
    "taille_retiree": hoster_film("A", size=None),
}


@pytest.mark.parametrize("change", SAME_CONTENT)
async def test_same_content_stays_the_same_release(bridge_factory, tmp_path, change):
    bridge, old = await known(bridge_factory, tmp_path, hoster_film("A"))
    catalog_provider(tmp_path, [SAME_CONTENT[change]])
    links, reason = await bridge.services.links_for(old, "default")
    assert links and reason == ""
    bridge.services.db.execute("DELETE FROM provider_cache")
    assert await movie_ids(bridge) == [old]


# -- Relecture des corrections -----------------------------------------------


def film_at(link: str, **extra) -> dict:
    return {"url": HOSTER + link, **extra}


SHOW = "Show.S01.FRENCH.720p.WEB-DL-GRP"
HEALTHY = {
    "pack_un_lien_par_episode": {
        "name": SHOW,
        "size": "2 GB",
        "links": [
            {"url": HOSTER + "1", "package": "p", "filename": "Show.S01E01.720p.mkv", "size": 9**9},
            {
                "url": HOSTER + "2",
                "package": "p",
                "filename": "Show.S01E02.720p.mkv",
                "size": 8**10,
            },
        ],
    },
    "decoupages_differents": {
        "name": FILM,
        "size": "4 GB",
        "links": [
            *(
                {"url": f"https://1fichier.com/?{n}", "package": "a", "part": n, "size": 2**30}
                for n in (1, 2, 3, 4)
            ),
            *(
                {"url": f"https://rapidgator.net/{n}", "package": "b", "part": n, "size": 2**31}
                for n in (1, 2)
            ),
        ],
    },
    "go_et_gio": {
        "name": FILM,
        "size": "4.2 GB",
        "links": [film_at("x", size=4_200_000_000)],
    },
    "deux_miroirs_de_meme_hebergeur": {
        "name": FILM,
        "links": [film_at("x", size=4 * 10**9), film_at("y", size=2 * 10**9)],
    },
}


@pytest.mark.parametrize("case", HEALTHY)
async def test_healthy_release_is_not_retired(bridge_factory, tmp_path, case):
    entry = {"id": "r", "imdb_id": "tt0000001", **HEALTHY[case]}
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    services = bridge.services
    seen = set()
    for _ in range(3):
        services.db.execute("DELETE FROM provider_cache")
        query = series_query() if "Show" in entry["name"] else movie_query()
        (group,) = (await services.engine.search(Profile(), query)).groups
        links, reason = await services.links_for(group.primary.id, "default")
        assert links, reason
        seen.add(group.primary.id)
    assert len(seen) == 1


async def test_direct_mirrors_of_different_sizes_keep_playing(bridge_factory, tmp_path, media):
    links = [playable(f"{media}/sized/{n}/film.mp4", filename="film.mp4") for n in (5000, 90000)]
    bridge = await bridge_factory([catalog_provider(tmp_path, [film(links)])])
    streams = await bridge.streams("tt0000001")
    assert len(streams) == 2
    for stream in streams:
        assert (await bridge.client.get(path_of(stream["url"]))).status_code == 302


FALSE_FRIENDS = {
    "remake_sans_resolution": (
        "Dune.2021.FRENCH.DVDRip.XviD-GRP",
        "Dune.1984.FRENCH.DVDRip.XviD-GRP.avi",
    ),
    "serie_derivee": ("NCIS.S01E01.FRENCH.720p", "NCIS.Los.Angeles.S01E01.FRENCH.720p.mkv"),
    "serie_numerotee": ("Show.S01E01.FRENCH.720p", "Show.2.S01E01.FRENCH.720p.mkv"),
    "suite_sans_annee": ("Alien.1979.1080p", "Alien.Romulus.1080p.mkv"),
    "annee_seule": (FILM, "AutreFilm.2020.mkv"),
    "definition_seule": (FILM, "Autre.Film.1080p.mkv"),
}
TRUE_FRIENDS = {
    "crochets_du_titre": ("[REC].2007.1080p", "[REC].2007.1080p.mkv"),
    "elision": ("L'Arnacoeur.2010.1080p", "LArnacoeur.2010.1080p.mkv"),
    "lettre_x": ("X-Men.2000.1080p", "XMen.2000.1080p.mkv"),
    "volume": ("Kill.Bill.Volume.2.2004.1080p", "Kill.Bill.Vol.2.2004.1080p.mkv"),
    "ordinal": ("Dune.Deuxieme.Partie.2024.1080p", "Dune.Part.Two.2024.1080p.mkv"),
    "premiere": ("Dune.Premiere.Partie.2021.1080p", "Dune.Part.One.2021.1080p.mkv"),
    "episode_de_saga": (
        "Star.Wars.Un.Nouvel.Espoir.1977.1080p",
        "Star.Wars.Episode.IV.Un.Nouvel.Espoir.1977.1080p.mkv",
    ),
    "mot_omis": (
        "Asterix.et.Obelix.Mission.Cleopatre.2002.1080p",
        "Asterix.Mission.Cleopatre.2002.1080p.mkv",
    ),
    "site_vip": (FILM, f"Wawacity.vip - {FILM}.mkv"),
    "site_cam": (FILM, f"Zone-Telechargement.cam - {FILM}.mkv"),
    "pack_multi_saisons": ("Show.S01-S03.FRENCH.720p", "Show.S02E01.FRENCH.720p.mkv"),
    "hdr_generique": ("Film.2020.2160p.HDR", "Film.2020.2160p.HDR10.mkv"),
    "slug_de_page": (FILM, "telecharger-film-french.html"),
}


@pytest.mark.parametrize("case", FALSE_FRIENDS)
def test_false_friends_are_refused(case):
    name, filename = FALSE_FRIENDS[case]
    assert contradiction(release_from_name("a", name), filename)


@pytest.mark.parametrize("case", TRUE_FRIENDS)
def test_true_names_are_kept(case):
    name, filename = TRUE_FRIENDS[case]
    assert contradiction(release_from_name("a", name), filename) == ""


async def test_revoked_token_closes_its_play_links(bridge_factory, tmp_path, media):
    catalog = catalog_provider(tmp_path, [film([playable(f"{media}/media/film.mp4")])])
    bridge = await bridge_factory([catalog])
    (stream,) = await bridge.streams("tt0000001")
    token = bridge.services.tokens.list()[0]["id"]
    assert bridge.services.tokens.revoke(token) == 1
    assert (await bridge.client.get(path_of(stream["url"]))).status_code == 404


async def test_replaced_initial_token_is_revoked(bridge_factory, tmp_path, media):
    catalog = catalog_provider(tmp_path, [film([playable(f"{media}/media/film.mp4")])])
    await bridge_factory([catalog])
    second = await bridge_factory([catalog], stremio_token="nouveau-jeton-0123456789")
    assert (await second.client.get(f"/{TOKEN}/manifest.json")).status_code == 404
    assert (await second.client.get("/nouveau-jeton-0123456789/manifest.json")).status_code == 200


async def test_no_nzb_for_a_release_retired_while_checked(bridge_factory, tmp_path):
    first = catalog_provider(tmp_path, [hoster_film("A")], name="un")
    second = catalog_provider(tmp_path, [hoster_film("M", ident="autre")], name="deux")
    bridge = await bridge_factory([first, second])
    (item,) = await bridge.items(t="movie", imdbid="tt0000001")
    primary = bridge.services.engine.load(item.findtext("guid").removeprefix("ddlb-"))
    name = primary.release.provider
    ident = "film" if name == "un" else "autre"
    catalog_provider(tmp_path, [hoster_film("B", size="4 GB", ident=ident)], name=name)
    bridge.services.resolver._links.clear()
    bridge.services.db.execute("DELETE FROM resolutions")
    assert (await bridge.nzb(item)).status_code == 410


async def test_substitution_during_delivery_sends_nothing(bridge_factory, tmp_path, rdt):
    settings = rdt_settings(rdt, rdt_poll_seconds=60)
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **settings)
    rdt.add_file(await grab(bridge))
    client = bridge.services.rdt
    real, reads = client.get_ddl, []

    async def get_ddl(post_url):
        reads.append(post_url)
        if len(reads) == 2:  # une recherche retire la release pendant la relecture
            bridge.services.db.execute("UPDATE releases SET superseded = 1")
        return await real(post_url)

    client.get_ddl = get_ddl
    assert await process(bridge) == "failed"
    assert rdt.link_posts == []


async def test_uncertain_send_is_not_repeated_at_once(bridge_factory, tmp_path, rdt):
    from ddl_bridge.net.http import FetchError

    settings = rdt_settings(rdt, rdt_poll_seconds=60)
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **settings)
    rdt.add_file(await grab(bridge))
    sent = []

    async def add_links(torrent_id, links):
        sent.append(links)
        raise FetchError("délai")

    bridge.services.rdt.add_links = add_links
    for _ in range(3):
        await process(bridge)
    assert len(sent) == 1
    assert only(bridge.services.delivery).detail == "envoi_incertain"


@pytest.mark.parametrize(
    "bad", ["https://[abc/x", "https://1fichier.com/?a\nhttps://evil.example/x"]
)
async def test_bad_link_does_not_spoil_the_rest(bridge_factory, tmp_path, bad):
    entries = [
        film([film_at("x")]),
        film([{"url": bad}], name="Film.2020.FRENCH.720p.WEB-DL-GRP", ident="casse"),
    ]
    bridge = await bridge_factory([catalog_provider(tmp_path, entries)])
    (release_id,) = await movie_ids(bridge)
    assert await bridge.services.links_for(release_id, "default") == ([HOSTER + "x"], "")


async def test_renewed_url_without_filename_keeps_playing(bridge_factory, tmp_path, media):
    entry = film([playable(f"{media}/media/film.mp4?t=1")])
    bridge = await bridge_factory([catalog_provider(tmp_path, [entry])])
    (stream,) = await bridge.streams("tt0000001")
    catalog_provider(tmp_path, [film([playable(f"{media}/media/film.mp4?t=2")])])
    bridge.services.resolver._links.clear()
    assert (await bridge.client.get(path_of(stream["url"]))).status_code == 302


async def test_substitution_after_a_rollback_is_still_seen(bridge_factory, tmp_path):
    bridge, old = await known(bridge_factory, tmp_path, hoster_film("A"))
    bridge.services.db.execute("UPDATE releases SET size_ref = NULL, base_id = NULL")
    catalog_provider(tmp_path, [hoster_film("B", size="4 GB")])
    assert await bridge.services.links_for(old, "default") == ([], "fichier_substitue")


def test_two_processes_can_migrate_at_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from ddl_bridge.db.database import Database

    for attempt in range(20):
        path = tmp_path / f"{attempt}.sqlite"
        with ThreadPoolExecutor(4) as pool:
            for database in pool.map(Database, [path] * 4):
                database.close()


# -- Seconde relecture -------------------------------------------------------


EPISODE = "Show.S01E02.FRENCH.720p.WEB-DL-GRP"
KEPT_AGAIN = {
    "episode_numerote": (EPISODE, "Episode.02.VF.mkv"),
    "episode_en_clair": (EPISODE, "Episode 2 FRENCH.mkv"),
    "numero_seul": (EPISODE, "02.FRENCH.mkv"),
    "repere_e": (EPISODE, "E02.FRENCH.mkv"),
    "pack_numerote": (SHOW, "Episode.02.FRENCH.mkv"),
    "crochet_de_site": (FILM, f"[Torrent911] {FILM}.mkv"),
    "crochet_d_equipe": (EPISODE, f"[Team] {EPISODE}.mkv"),
    "disque": (FILM, "CD1.FRENCH.avi"),
    "rendu_original": (FILM, "original_1080p.mp4"),
    "lecteur_embarque": (FILM, "embed-1080p.html"),
    "liste_hls": (FILM, "stream-2-1080p.m3u8"),
    "premiere_partie_sans_annee": ("Dune.2021.FRENCH.1080p", "Dune.Premiere.Partie.1080p.mkv"),
}
REFUSED_AGAIN = {
    "integrale_d_une_saison": ("Show.S01.INTEGRALE.FRENCH.1080p", "Show.S02E01.FRENCH.1080p.mkv"),
    "hors_de_la_plage": ("Show.S01-S03.FRENCH.720p", "Show.S05E01.FRENCH.720p.mkv"),
    "annee_seule_meme_titre": ("Dune.2021.FRENCH.1080p", "Dune.1984.mkv"),
    "crochet_et_autre_film": (FILM, "[Team] AutreFilm.2020.FRENCH.1080p.mkv"),
}


@pytest.mark.parametrize("case", KEPT_AGAIN)
def test_usual_names_are_kept(case):
    name, filename = KEPT_AGAIN[case]
    assert contradiction(release_from_name("a", name), filename) == ""


@pytest.mark.parametrize("case", REFUSED_AGAIN)
def test_other_works_are_still_refused(case):
    name, filename = REFUSED_AGAIN[case]
    assert contradiction(release_from_name("a", name), filename)


async def test_withdrawn_links_are_forgotten_at_once(bridge_factory, tmp_path):
    bridge, release_id = await known(bridge_factory, tmp_path, hoster_film("A"))
    resolver = bridge.services.resolver
    item = bridge.services.engine.load(release_id)
    assert await resolver.candidates(item)
    catalog_provider(tmp_path, [film([])])
    assert await resolver.candidates(item, fresh=True) == []
    assert await resolver.candidates(item) == []


async def test_interrupted_send_is_not_repeated_at_once(bridge_factory, tmp_path, rdt):
    settings = rdt_settings(rdt, rdt_poll_seconds=60)
    bridge = await bridge_factory([catalog_provider(tmp_path, [release()])], **settings)
    rdt.add_file(await grab(bridge))
    sent = []

    class Stopped(BaseException):
        pass

    async def add_links(torrent_id, links):
        sent.append(links)
        if len(sent) == 1:
            raise Stopped  # arrêt du processus pendant l'envoi
        return 200, ""

    bridge.services.rdt.add_links = add_links
    with pytest.raises(Stopped):
        await process(bridge)
    await process(bridge)
    assert len(sent) == 1


async def test_a_mirror_that_leaves_is_not_a_substitution(bridge_factory, tmp_path, media):
    small = playable(f"{media}/sized/5000/film.mp4", filename="film.mp4")
    large = playable(f"{media}/sized/90000/film.mp4", filename="film.mp4")
    bridge = await bridge_factory([catalog_provider(tmp_path, [film([small])])])
    seen = []
    for links in ([small], [small, large], [large], [small]):
        catalog_provider(tmp_path, [film(links)])
        bridge.services.resolver._links.clear()
        bridge.services.db.execute("DELETE FROM resolutions")
        bridge.services.db.execute("DELETE FROM provider_cache")
        streams = await bridge.streams("tt0000001")
        seen.append(len(streams))
    assert seen == [1, 2, 1, 1]
    assert len(bridge.services.db.fetchall("SELECT id FROM releases")) == 1


async def test_bad_remote_link_is_dropped_alone(bridge_factory, tmp_path):
    from ddl_bridge.providers.builtin.remote_http.provider import RemoteHttpProvider

    provider = RemoteHttpProvider.__new__(RemoteHttpProvider)
    provider.log = logging.getLogger("test")

    async def call(path, payload):
        return {"candidates": [{"url": "https://[abc/x"}, {"url": HOSTER + "bon"}]}

    provider._call = call
    links = await provider.get_links(release_from_name("a", FILM))
    assert [link.url for link in links] == [HOSTER + "bon"]
