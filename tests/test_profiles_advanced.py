"""Lot 2 : filtres, classement et limites des profils."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from conftest import NS, catalog_provider
from ddl_bridge.profiles import Profile, parse_profiles
from ddl_bridge.sdk import Media, MediaType, SearchQuery
from ddl_bridge.search.ranking import explain
from ddl_bridge.services import snapshot

GIB = 1024**3


def entry(ident: str, name: str, **extra) -> dict:
    link = {"url": f"https://1fichier.com/?{ident}"}
    return {"id": ident, "name": name, "links": [link], **extra}


CATALOG = [
    entry(
        "remux", "Film.2020.MULTi.VFF.2160p.REMUX.DV.HDR10+.HEVC.TrueHD.Atmos.7.1-A", size=60 * GIB
    ),
    entry("hdr", "Film.2020.FRENCH.2160p.WEB-DL.HDR10.HEVC.EAC3.5.1-B", size=15 * GIB),
    entry("avc", "Film.2020.FRENCH.1080p.WEB-DL.x264.AAC-C", size=5 * GIB),
    entry("av1", "Film.2020.VOSTFR.1080p.WEB-DL.AV1.OPUS-D", size=3 * GIB),
    entry("cam", "Film.2020.FRENCH.720p.HDTS.x264-E", size=1 * GIB),
    entry("bare", "Film.2020.FRENCH.WEB-F"),
]


def query() -> SearchQuery:
    media = Media(type=MediaType.MOVIE, title="Film", year=2020)
    return SearchQuery(media=media, media_type=MediaType.MOVIE)


@pytest.fixture
async def services(bridge_factory, tmp_path):
    provider = catalog_provider(tmp_path, CATALOG)
    return (await bridge_factory([provider])).services


async def ids(services, profile: Profile) -> list[str]:
    result = await services.engine.search(profile, query())
    return [group.primary.release.ref for group in result.groups]


async def test_a_historical_profile_keeps_its_behaviour(services):
    old = Profile(resolutions=("2160p", "1080p"), max_size_gb=20)
    assert await ids(services, old) == ["hdr", "avc", "av1"]
    assert await ids(services, Profile()) == ["remux", "hdr", "avc", "av1", "cam", "bare"]


@pytest.mark.parametrize(
    ("values", "kept"),
    [
        ({"video_codecs": ["h264"]}, {"avc", "cam", "bare"}),
        ({"video_codecs": ["h264"], "unknown": "reject"}, {"avc", "cam"}),
        ({"excluded_video_codecs": ["AV1", "HEVC"]}, {"avc", "cam", "bare"}),
        ({"audio_codecs": ["ddp", "aac"]}, {"hdr", "avc", "cam", "bare"}),
        ({"excluded_audio_codecs": ["Atmos"]}, {"hdr", "avc", "av1", "cam", "bare"}),
        ({"sources": ["web-dl"]}, {"hdr", "avc", "av1", "cam", "bare"}),
        ({"sources": ["web-dl"], "unknown": {"source": "reject"}}, {"hdr", "avc", "av1", "bare"}),
        ({"excluded_sources": ["REMUX"]}, {"hdr", "avc", "av1", "cam", "bare"}),
        ({"hdr": ["HDR10"]}, {"hdr", "avc", "av1", "cam", "bare"}),
        ({"excluded_hdr": ["DV"]}, {"hdr", "avc", "av1", "cam", "bare"}),
        ({"excluded_hdr": ["HDR"]}, {"avc", "av1", "cam", "bare"}),
        ({"hdr": ["HDR"], "unknown": {"hdr": "reject"}}, {"remux", "hdr"}),
        ({"min_size_gb": 4, "max_size_gb": 20}, {"hdr", "avc", "bare"}),
        ({"min_size_gb": 4, "unknown": {"size": "reject"}}, {"remux", "hdr", "avc"}),
        ({"exclude_cam": True}, {"remux", "hdr", "avc", "av1", "bare"}),
        ({"resolutions": ["4K"]}, set()),
    ],
)
async def test_filters(services, values, kept):
    if values == {"resolutions": ["4K"]}:
        # Les valeurs historiques ne sont pas réinterprétées.
        assert await ids(services, Profile(**values)) == []
        return
    assert set(await ids(services, Profile(**values))) == kept


async def test_rejections_are_explained_per_provider(services):
    profile = Profile(excluded_sources=("REMUX",), exclude_cam=True)
    result = await services.engine.search(profile, query())
    assert result.reports[0].rejected == {"profil_source": 1, "profil_cam": 1}
    release = next(i.release for g in result.groups for i in g.members)
    assert profile.rejections(release) == []


async def test_ranking_is_configurable_and_stable(services):
    browser = Profile(
        video_codec_order=("x264", "unknown", "x265"),
        hdr_order=("unknown", "HDR10"),
        sort=("video_codec", "hdr", "resolution"),
    )
    first = await ids(services, browser)
    assert first[:2] == ["avc", "cam"] and first[-1] == "av1"  # non listé : en queue
    assert first == await ids(services, browser)
    assert (await ids(services, Profile(sort=("size_asc",))))[:2] == ["cam", "av1"]
    assert (await ids(services, Profile(sort=("size_desc",))))[-1] == "bare"
    assert (await ids(services, Profile(sort=("score",))))[-1] == "cam"
    assert (await ids(services, Profile(language_order=("VOSTFR",))))[0] == "av1"


async def test_explain_gives_value_and_rank(services):
    profile = Profile(sort=("resolution", "language", "size_desc", "provider", "score"))
    result = await services.engine.search(profile, query())
    lines = explain(profile, result.groups[0].primary.release)
    assert [line["criterion"] for line in lines] == list(profile.sort)
    assert lines[0]["value"] == ["2160p"] and lines[0]["rank"] == 0


@pytest.mark.parametrize(
    "values",
    [
        {"video_codecs": ["mpeg9"]},
        {"hdr_order": ["super-hdr"]},
        {"sources": ["unknown"]},
        {"sort": ["popularity"]},
        {"unknown": "ignore"},
        {"max_results": -1},
        {"min_size_gb": float("nan")},
        {"excluded_codecs": ["x265"]},
    ],
)
def test_invalid_values_are_refused(values):
    with pytest.raises(ValueError):
        Profile(**values)


def test_the_documented_example_is_valid():
    path = Path(__file__).parent.parent / "examples" / "profiles.complete.yaml"
    profiles = parse_profiles(path.read_bytes(), strict=True)
    assert {"default", "arr", "navigateur", "androidtv", "uhd"} <= set(profiles)
    assert profiles["androidtv"].for_type(MediaType.MOVIE).max_size_gb == 60


def test_media_variants_are_opt_in():
    profiles = parse_profiles(
        "profiles:\n  arr: {}\n  arr-series: {max_size_gb: 4}\n  tv-movie: {max_size_gb: 2}\n"
    )
    arr = profiles["arr"]
    assert arr.for_type(MediaType.SERIES).max_size_gb == 4
    assert arr.for_type("series") is profiles["arr-series"]
    assert arr.for_type(MediaType.MOVIE) is arr and arr.for_type(None) is arr
    # Sans profil « tv », la variante reste un profil ordinaire.
    assert "tv" not in profiles


def write_profiles(services, body: str) -> None:
    services.settings.config_dir.mkdir(parents=True, exist_ok=True)
    (services.settings.config_dir / "profiles.yaml").write_text(body, encoding="utf-8")


async def test_variants_limits_and_reload_reach_both_outputs(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, CATALOG)])
    services = bridge.services
    everything = await bridge.items(t="movie", q="Film")
    assert len(everything) == 6
    guids = {item.findtext("title"): item.findtext("guid") for item in everything}

    write_profiles(
        services,
        "profiles:\n"
        "  arr: {}\n"
        "  arr-movie: {max_results: 3, max_per_resolution: 1, exclude_cam: true}\n",
    )
    assert await services.reload_configuration(snapshot(services.settings.config_dir))
    limited = await bridge.items(t="movie", q="Film")
    assert [item.findtext("guid") for item in limited] == [
        guids[item.findtext("title")] for item in limited
    ]
    assert len(limited) == 3  # une par définition : 2160p, 1080p, inconnue
    feed = await bridge.newznab(t="movie", q="Film")
    total = feed.find(f"channel/{NS}response")
    assert total.get("total") == "3"
    pages = [await bridge.titles(t="movie", q="Film", limit=2, offset=o) for o in (0, 2)]
    assert [len(p) for p in pages] == [2, 1] and not set(pages[0]) & set(pages[1])


async def test_newznab_announces_every_format(bridge_factory, tmp_path):
    bridge = await bridge_factory([catalog_provider(tmp_path, CATALOG[:1])])
    (item,) = await bridge.items(t="movie", q="Film")
    assert "DV.HDR10+" in item.findtext("title") and "Atmos" in item.findtext("title")
    attrs = {a.get("name"): a.get("value") for a in item.findall(f"{NS}attr")}
    assert attrs["audio_channels"] == "7.1"
    assert "HDR10+" in attrs["hdr_formats"] and "TrueHD" in attrs["audio_formats"]
    assert ET.tostring(item)


async def test_stremio_describes_formats_and_applies_limits(bridge_factory, tmp_path, media):
    def release(ident: str, name: str) -> dict:
        link = {
            "url": f"{media}/media/{ident}.mp4",
            "package": "direct",
            "filename": f"{ident}.mp4",
        }
        return {
            "id": ident,
            "name": name,
            "title": "Sintel",
            "imdb_id": "tt1727587",
            "size": "1.2 GB",
            "links": [link],
        }

    catalog = [
        release("big", "Sintel.2010.MULTi.2160p.WEB-DL.DV.HDR10.EAC3.Atmos.5.1.HEVC"),
        release("small", "Sintel.2010.VOSTFR.720p.WEB-DL.x264"),
    ]
    bridge = await bridge_factory([catalog_provider(tmp_path, catalog)])
    streams = await bridge.streams("tt1727587")
    assert len(streams) == 2
    text = streams[0]["description"]
    assert "DV HDR10" in text and "EAC3 Atmos 5.1" in text
    assert "ST FR" in streams[1]["description"]

    write_profiles(bridge.services, "profiles:\n  default: {max_results: 1}\n")
    assert await bridge.services.reload_configuration(snapshot(bridge.services.settings.config_dir))
    assert len(await bridge.streams("tt1727587")) == 1
