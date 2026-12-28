"""Lot 1 : un même moteur, deux contrats de sortie."""

from xml.etree import ElementTree as ET

from conftest import NS
from ddl_bridge.testing import media_server

SINTEL = "Sintel.2010.MULTi.VFF.1080p.WEB-DL.x264-DEMO"


async def test_same_title_through_manifest_and_newznab(bridge):
    manifest = (await bridge.client.get("/stremio-token-0123456789/manifest.json")).json()
    assert manifest["catalogs"] == []
    assert manifest["types"] == ["movie", "series"]
    assert manifest["idPrefixes"] == ["tt"]

    streams = await bridge.streams("tt1727587")
    assert streams[0]["description"].startswith(SINTEL)
    assert streams[0]["url"].endswith(f"/media/{SINTEL}.mp4")
    assert streams[0]["behaviorHints"]["filename"] == f"{SINTEL}.mp4"
    assert "infoHash" not in streams[0]

    assert await bridge.titles(t="movie", imdbid="1727587") == [SINTEL]


async def test_caps(bridge):
    root = await bridge.newznab(t="caps")
    assert root.tag == "caps"
    assert root.find("searching/movie-search").get("supportedParams") == "q,imdbid"
    assert root.find("searching/tv-search").get("supportedParams") == "q,season,ep,imdbid"
    assert {c.get("id") for c in root.findall("categories/category")} == {"2000", "5000"}


async def test_api_key_required(bridge):
    for params in ({"t": "caps"}, {"t": "search"}):
        response = await bridge.client.get("/api", params={**params, "apikey": "faux"})
        assert ET.fromstring(response.content).get("code") == "100"


async def test_item_metadata_is_real(bridge):
    (item,) = await bridge.items(t="movie", imdbid="tt1727587")
    attrs = {}
    for attr in item.findall(f"{NS}attr"):
        attrs.setdefault(attr.get("name"), []).append(attr.get("value"))
    assert attrs["category"] == ["2000", "2040"]
    assert attrs["imdb"] == ["1727587"]
    assert attrs["size"] == [str(int(1.2 * 1024**3))]
    assert item.find("enclosure").get("type") == "application/x-nzb"
    assert item.findtext("pubDate") == "Tue, 01 Dec 2026 12:00:00 +0000"
    assert item.findtext("guid").startswith("ddlb-")


async def test_rss_pagination_and_categories(bridge):
    everything = await bridge.titles(t="search")
    assert len(everything) == 4  # la version sans miroir libre est absente
    assert not any("Elephants" in t for t in everything)
    first = await bridge.titles(t="search", limit="2", offset="0")
    second = await bridge.titles(t="search", limit="2", offset="2")
    assert first + second == everything
    root = await bridge.newznab(t="search", limit="2")
    assert int(root.find(f"channel/{NS}response").get("total")) >= 4
    assert len(await bridge.titles(t="search", cat="5000")) == 2
    assert len(await bridge.titles(t="search", cat="5040")) == 2
    assert await bridge.titles(t="search", cat="2045") == []


async def test_tv_search_and_q(bridge):
    assert await bridge.titles(t="tvsearch", q="Pioneer One", season="1", ep="2") == [
        "Pioneer.One.S01E02.MULTi.VFF.720p.WEB-DL.x264-DEMO"
    ]
    assert len(await bridge.titles(t="tvsearch", imdbid="tt1748166", season="1")) == 2
    assert await bridge.titles(t="tvsearch", q="Pioneer One", season="2") == []
    assert await bridge.titles(t="search", q="Sintel 2010") == [SINTEL]
    assert await bridge.titles(t="search", q="inconnu") == []


async def test_bad_parameters(bridge):
    assert (await bridge.newznab(t="tvsearch", season="abc")).get("code") == "201"
    assert (await bridge.newznab(t="music")).get("code") == "203"


async def test_stremio_series_and_empty(bridge):
    streams = await bridge.streams("tt1748166:1:2", "series")
    assert len(streams) == 1
    assert "S01E02" in streams[0]["description"]
    assert await bridge.streams("tt1748166:1:9", "series") == []
    assert await bridge.streams("tt9999999") == []
    assert await bridge.streams("kitsu:12") == []


async def test_protected_first_candidate_falls_back_to_free_mirror(bridge):
    streams = await bridge.streams("tt1254207")
    assert [s["url"].rsplit("/", 1)[-1] for s in streams] == [
        "Big.Buck.Bunny.2008.FRENCH.720p.WEB-DL.x264-DEMO.mp4"
    ]
    assert await bridge.titles(t="movie", imdbid="tt1254207")
    assert bridge.services.excluded["interaction_required"] >= 1


async def test_no_free_mirror_excludes_release(bridge):
    assert await bridge.streams("tt0807840") == []
    assert await bridge.titles(t="movie", imdbid="tt0807840") == []
    page = await bridge.client.get("/diagnostics.json", headers={"X-Api-Key": "admin-key"})
    assert page.json()["excluded_candidates"]["interaction_required"] >= 1


async def test_search_never_creates_delivery_and_head_does_not_either(bridge):
    (item,) = await bridge.items(t="movie", imdbid="tt1727587")
    await bridge.streams("tt1727587")
    assert (await bridge.nzb(item, "HEAD")).status_code == 200
    assert bridge.services.delivery.list() == []
    assert (await bridge.nzb(item)).status_code == 200
    assert [d.state for d in bridge.services.delivery.list()] == ["pending"]


async def test_nzb_link_must_be_signed(bridge):
    (item,) = await bridge.items(t="movie", imdbid="tt1727587")
    url = item.find("enclosure").get("url").replace("http://ddl-bridge:8787", "")
    for tampered in (
        url.replace("profile=default", "profile=autre"),
        url[:-2] + "xx",
        url.split("?")[0],
    ):
        response = await bridge.client.get(tampered)
        assert response.status_code == 403
    assert bridge.services.delivery.list() == []


async def test_bridge_never_transfers_media(bridge):
    await bridge.streams("tt1727587")
    probes = [h for h in media_server.Handler.hits if h[1].startswith("/media/")]
    assert probes and all(rng == "bytes=0-1023" for _, _, rng in probes)


async def test_revoked_token(bridge):
    token = bridge.services.tokens.create("default", "tv")
    assert (await bridge.client.get(f"/{token}/manifest.json")).status_code == 200
    identifier = next(r["id"] for r in bridge.services.tokens.list() if r["label"] == "tv")
    assert bridge.services.tokens.revoke(identifier) == 1
    assert (await bridge.client.get(f"/{token}/manifest.json")).status_code == 404
    response = await bridge.client.get(f"/{token}/stream/movie/tt1727587.json")
    assert response.status_code == 404


async def test_cors_and_prefix(bridge_factory, tmp_path, media):
    from ddl_bridge.demo import demo_provider

    prefixed = await bridge_factory(
        [demo_provider(tmp_path / "demo", media)], public_url="https://tv.example/ddl"
    )
    path = "/ddl/stremio-token-0123456789/manifest.json"
    response = await prefixed.client.get(path, headers={"Origin": "https://web.stremio.com"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"


async def test_health_and_diagnostics_are_private(bridge):
    assert (await bridge.client.get("/healthz")).json() == {"status": "ok"}
    assert (await bridge.client.get("/readyz")).status_code == 200
    assert (await bridge.client.get("/version")).json()["version"]
    assert (await bridge.client.get("/diagnostics")).status_code == 401
    page = await bridge.client.get("/diagnostics", auth=("admin", "admin-key"))
    assert page.status_code == 200 and "Fournisseurs" in page.text
    (item,) = await bridge.items(t="movie", imdbid="tt1727587")
    release_page = item.findtext("comments").replace("http://ddl-bridge:8787", "")
    fiche = await bridge.client.get(release_page)
    assert fiche.status_code == 200 and "hoster.demo.invalid" not in fiche.text
    rid = item.findtext("guid").removeprefix("ddlb-")
    assert (await bridge.client.get(f"/diagnostics/releases/{rid}/links")).status_code == 401
    links = await bridge.client.get(
        f"/diagnostics/releases/{rid[:12]}/links", headers={"X-Api-Key": "admin-key"}
    )
    assert links.text.startswith("https://hoster.demo.invalid/")


async def test_qualification_timeout_is_reported_without_publishing(bridge, monkeypatch):
    import asyncio

    async def slow(*args, **kwargs):
        await asyncio.sleep(10)

    monkeypatch.setattr(bridge.services.resolver, "qualify", slow)
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", 0.05)
    response = await bridge.client.get(
        "/api", params={"t": "movie", "q": "Sintel", "apikey": "nzb-key"}
    )
    assert response.headers["X-DDL-Qualification-Status"] == "timeout"
    assert not ET.fromstring(response.content).findall("channel/item")
    assert not bridge.services.delivery.list()
    diagnostics = (
        await bridge.client.get("/diagnostics.json", headers={"X-API-Key": "admin-key"})
    ).json()
    report = diagnostics["last_qualification"]["newznab"]
    assert report["status"] == "timeout" and report["groups_remaining"] >= 1
    assert diagnostics["providers"][0]["version"]


async def test_qualification_reports_verification_without_exposing_link(bridge):
    response = await bridge.client.get(
        "/api", params={"t": "movie", "imdbid": "tt0807840", "apikey": "nzb-key"}
    )
    assert not ET.fromstring(response.content).findall("channel/item")
    assert response.headers["X-DDL-Qualification-Status"] == "complete"
    report = bridge.services.last_qualification["newznab"]
    assert report["excluded_candidates"]["interaction_required"] >= 1
    assert not bridge.services.delivery.list()


async def test_cached_search_headers(bridge):
    params = {"t": "movie", "q": "Sintel", "apikey": "nzb-key"}
    first = await bridge.client.get("/api", params=params)
    second = await bridge.client.get("/api", params=params)
    assert first.headers["X-DDL-Search-Cached"] == "false"
    assert second.headers["X-DDL-Search-Cached"] == "true"
    assert (
        first.headers["X-DDL-Search-Partial"] == second.headers["X-DDL-Search-Partial"] == "false"
    )
