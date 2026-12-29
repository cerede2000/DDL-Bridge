"""Lot 2 : détails ajoutés au parseur, sans toucher aux champs d'identité."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ddl_bridge.parsing.release import parse_release
from ddl_bridge.parsing.traits import traits
from ddl_bridge.sdk import MediaType, Release
from ddl_bridge.sdk.identity import edition_key

BASELINE = json.loads(
    (Path(__file__).parent / "data" / "parser_baseline.json").read_text(encoding="utf-8")
)
# L'ordre des colonnes du corpus figé.
FIELDS = (
    "title",
    "year",
    "season",
    "episodes",
    "languages",
    "resolution",
    "source",
    "video_codec",
    "audio_codec",
    "hdr",
    "group",
)


def release(name: str, **fields) -> Release:
    parsed = parse_release(name)
    values = {
        key: getattr(parsed, key)
        for key in (
            "languages",
            "resolution",
            "source",
            "video_codec",
            "audio_codec",
            "hdr",
            "group",
            "season",
            "episodes",
            "year",
        )
    }
    values.update(fields)
    kind = MediaType.MOVIE if parsed.season is None else MediaType.SERIES
    return Release(type=kind, provider="p", ref=name, title=parsed.title, name=name, **values)


@pytest.mark.parametrize("name", sorted(BASELINE))
def test_fields_that_make_release_identity_are_unchanged(name):
    parsed = parse_release(name)
    found = [getattr(parsed, field) for field in FIELDS]
    assert [list(v) if isinstance(v, tuple) else v for v in found] == BASELINE[name]


def test_new_details_do_not_enter_the_edition_key():
    plain = release("Film.2020.1080p.WEB-DL.x264-GRP")
    detailed = plain.model_copy(
        update={
            "hdr_formats": ("HDR10",),
            "audio_formats": ("EAC3",),
            "audio_channels": "5.1",
            "subtitles": ("FR",),
        }
    )
    assert edition_key(detailed) == edition_key(plain)
    assert plain.type == MediaType.MOVIE


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "Film.2021.2160p.UHD.BluRay.DV.HDR10+.HEVC.TrueHD.Atmos.7.1-GRP",
            {
                "hdr_formats": ("DV", "HDR10+"),
                "audio_formats": ("TrueHD",),
                "atmos": True,
                "audio_channels": "7.1",
            },
        ),
        (
            "Film.2021.1080p.WEB-DL.EAC3.Atmos.x264-GRP",
            {"audio_formats": ("EAC3",), "atmos": True, "hdr_formats": ()},
        ),
        (
            "Film.2021.2160p.WEB.HLG.10bit.DTS-HD.MA.5.1.AC3.x265",
            {
                "hdr_formats": ("HLG",),
                "bit_depth": 10,
                "audio_formats": ("DTS-HD", "AC3"),
                "audio_channels": "5.1",
            },
        ),
        ("Film.2021.1080p.SDR.WEB.DDP5.1", {"hdr_formats": ("SDR",), "audio_channels": "5.1"}),
        ("Film.2021.720p.HDTS.x264", {"low_quality": "TS"}),
        ("Film.2021.CAM.XviD", {"low_quality": "CAM"}),
        ("Film.2021.DVDSCR.XviD", {"low_quality": "SCR"}),
        ("Film.2021.DVDRip.XviD", {"low_quality": None}),
        ("Film.2021.VOSTFR.1080p.WEB", {"subtitles": ("FR",)}),
        (
            "Film.1982.Final.Cut.REMASTERED.1080p.BluRay",
            {"edition": ("Final Cut", "Remastered")},
        ),
    ],
)
def test_details_read_from_the_name(name, expected):
    parsed = parse_release(name)
    assert {key: getattr(parsed, key) for key in expected} == expected


def test_nothing_is_supposed():
    parsed = parse_release("Film.2021")
    assert parsed.resolution is None and parsed.languages == () and parsed.source is None
    assert parsed.hdr_formats == parsed.audio_formats == parsed.subtitles == ()
    assert not parsed.atmos and parsed.audio_channels is None and parsed.bit_depth is None
    assert parse_release("Film.2021.DVDRip").resolution is None
    assert parse_release("Film.2020.1080p.UHD.BluRay").resolution == "1080p"


@pytest.mark.parametrize(
    "name", ["The.Cam.2018.1080p.WEB", "Extended.Family.2020.720p.WEB", "Ts.Eliot.2019.HDTV"]
)
def test_a_title_word_is_not_a_marker(name):
    parsed = parse_release(name)
    assert parsed.low_quality is None and parsed.edition == ()


def test_french_variants_and_declared_values_come_first():
    assert "VFF" in traits(release("Film.2020.TRUEFRENCH.1080p")).languages
    assert {"VFF", "VFQ", "VF2"} <= set(traits(release("Film.2020.MULTi.VF2.1080p")).languages)
    assert traits(release("Film.2020.VOSTFR.1080p")).subtitles == ("FR",)
    declared = release("Film.2020.1080p", hdr_formats=("DV",), audio_formats=("FLAC",))
    assert traits(declared).hdr == ("DV",) and traits(declared).audio == ("FLAC",)
    assert traits(release("Film.2020.2160p.HDR.HDR10")).hdr == ("HDR10",)
