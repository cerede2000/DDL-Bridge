"""Analyse de noms de releases francophones et internationales.

Les listes de marqueurs de langue et les motifs de source sont adaptés de
WACustom (MIT), ``utils/languages.py`` et ``utils/quality.py``. Aucune valeur
n'est inventée : ce qui n'est pas écrit dans le nom reste inconnu.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ddl_bridge.parsing.text import strip_accents

_SEP = r"[\s._\-\[\]\(\)+,/]"
_B = r"(?<![A-Za-z0-9])"
_E = r"(?![A-Za-z0-9])"

# Ordre : du plus précis au plus générique.
_LANGUAGE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("TRUEFRENCH", r"true[\s._-]?french"),
    ("VFF", r"vff"),
    ("VFQ", r"vfq"),
    ("VFI", r"vfi"),
    ("VF", r"vf2|vof|vf"),
    ("VOSTFR", r"vostfr|subfrench|st[\s._-]?fr"),
    ("MULTI", r"multi"),
    ("FRENCH", r"french"),
    ("VO", r"vo|vosten"),
)
FRENCH_AUDIO_TAGS = frozenset({"TRUEFRENCH", "VFF", "VFQ", "VFI", "VF", "FRENCH"})

# Une définition chiffrée prime : « 1080p.UHD.BluRay » est un 1080p tiré d'un UHD.
_RESOLUTIONS: tuple[tuple[str, str], ...] = (
    ("2160p", r"2160[pi]?|(?:3840|4096)[x×]2160"),
    ("1080p", r"1080[pi]?|fhd|full[\s._-]?hd|1920[x×]1080"),
    ("720p", r"720[pi]?|1280[x×]720"),
    ("480p", r"480[pi]?|(?:640|720)[x×]480"),
    ("2160p", r"4k|uhd|ultra[\s._-]?hd(?:light)?"),
)

_SOURCES: tuple[tuple[str, str], ...] = (
    ("REMUX", r"(?:bd)?remux"),
    ("BluRay", r"blu[\s._-]?ray"),
    ("BRRip", r"br[\s._-]?rip"),
    ("BDRip", r"bd[\s._-]?rip"),
    ("WEB-DL", r"web[\s._-]?dl"),
    ("HDLight", r"(?:4k|ultra[\s._-]?)?hdlight"),
    ("WEBRip", r"web[\s._-]?rip"),
    ("HDRip", r"hd[\s._-]?rip"),
    ("HDTV", r"hd[\s._-]?tv"),
    ("DVDRip", r"dvd[\s._-]?rip"),
    ("TVRip", r"tv[\s._-]?rip"),
    ("HDCAM", r"hd[\s._-]?cam|cam[\s._-]?rip"),
    ("WEB-DL", r"web"),
)

_VIDEO_CODECS = (
    ("x265", r"x[\s._-]?265|h[\s._-]?265|hevc"),
    ("x264", r"x[\s._-]?264|h[\s._-]?264|avc"),
    ("AV1", r"av1"),
    ("XviD", r"xvid|divx"),
)
_AUDIO_CODECS = (
    ("TrueHD", r"true[\s._-]?hd(?:[\s._-]?atmos)?|atmos[\s._-]?true[\s._-]?hd"),
    ("DTS-HD", r"dts[\s._-]?hd(?:[\s._-]?ma)?"),
    ("DTS", r"dts"),
    ("EAC3", r"e[\s._-]?ac[\s._-]?3|ddp(?:[\s._-]?[0-9][\s.]?[0-9])?|dd\+"),
    ("AC3", r"ac[\s._-]?3|dd(?:[\s._-]?5[\s.]1)?"),
    ("AAC", r"aac(?:[\s._-]?[0-9][\s.]?[0-9])?"),
    ("FLAC", r"flac"),
)
_HDR = (
    ("DV", r"dv|dovi|dolby[\s._-]?vision"),
    ("HDR10+", r"hdr10(?:\+|plus|p)"),
    ("HDR10", r"hdr10"),
    ("HDR", r"hdr"),
)


def _compile(patterns: tuple[tuple[str, str], ...]) -> tuple[tuple[str, re.Pattern[str]], ...]:
    return tuple(
        (label, re.compile(rf"{_B}(?:{pattern}){_E}", re.IGNORECASE)) for label, pattern in patterns
    )


_LANG_RE = _compile(_LANGUAGE_PATTERNS)
_RES_RE = _compile(_RESOLUTIONS)
_SRC_RE = _compile(_SOURCES)
_VID_RE = _compile(_VIDEO_CODECS)
_AUD_RE = _compile(_AUDIO_CODECS)
_HDR_RE = _compile(_HDR)

_SXE_RE = re.compile(
    rf"{_B}s(\d{{1,2}})[\s._-]?((?:e\d{{1,4}}(?:[\s._-]?(?:-|à|a)?[\s._-]?e?\d{{1,4}}(?![\dpi]))*)+){_E}",
    re.IGNORECASE,
)
_ALT_RE = re.compile(rf"{_B}(\d{{1,2}})x(\d{{2,3}}){_E}", re.IGNORECASE)
_FR_EP_RE = re.compile(
    rf"{_B}saison{_SEP}*(\d{{1,2}}){_SEP}*(?:-{_SEP}*)?(?:episode|ep){_SEP}*(\d{{1,4}}){_E}",
    re.IGNORECASE,
)
_SEASON_RE = re.compile(
    rf"{_B}(?:s(\d{{1,2}})|(?:saison|season){_SEP}*(\d{{1,2}})){_E}", re.IGNORECASE
)
_YEAR_RE = re.compile(rf"{_B}((?:19|20)\d{{2}}){_E}")
_GROUP_RE = re.compile(r"-([A-Za-z0-9]{2,20})$")
_EXT_RE = re.compile(r"\.(mkv|mp4|avi|m4v|ts|m2ts|webm|mov|nzb|rar|zip|7z)$", re.IGNORECASE)
_GROUP_STOPWORDS = {
    "dl",
    "ray",
    "rip",
    "hd",
    "fr",
    "french",
    "multi",
    "vostfr",
    "ma",
    "x264",
    "x265",
}


@dataclass(frozen=True)
class ParsedRelease:
    title: str = ""
    year: int | None = None
    season: int | None = None
    episodes: tuple[int, ...] = field(default_factory=tuple)
    languages: tuple[str, ...] = field(default_factory=tuple)
    resolution: str | None = None
    source: str | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    hdr: str | None = None
    group: str | None = None


def _first(patterns, text: str) -> tuple[str | None, int | None]:
    for label, regex in patterns:
        match = regex.search(text)
        if match:
            return label, match.start()
    return None, None


def _episode_list(block: str) -> tuple[int, ...]:
    """« E01E02 » → (1, 2) ; « E01-E04 » → (1, 2, 3, 4)."""
    tokens = re.findall(r"(-|à|a)?[\s._]*e?(\d{1,4})", block, re.IGNORECASE)
    episodes: list[int] = []
    for dash, number in tokens:
        value = int(number)
        if dash and episodes and 0 < value - episodes[-1] < 200:
            episodes.extend(range(episodes[-1] + 1, value + 1))
        else:
            episodes.append(value)
    return tuple(dict.fromkeys(episodes))


def parse_episode(text: str) -> tuple[int | None, tuple[int, ...], int | None]:
    """(saison, épisodes, position). Saison sans épisode = pack."""
    match = _SXE_RE.search(text)
    if match:
        return int(match.group(1)), _episode_list(match.group(2)), match.start()
    match = _FR_EP_RE.search(strip_accents(text))
    if match:
        return int(match.group(1)), (int(match.group(2)),), match.start()
    match = _ALT_RE.search(text)
    if match:
        return int(match.group(1)), (int(match.group(2)),), match.start()
    match = _SEASON_RE.search(text)
    if match:
        return int(match.group(1) or match.group(2)), (), match.start()
    return None, (), None


def parse_release(name: str) -> ParsedRelease:
    text = _EXT_RE.sub("", (name or "").strip())
    cut: list[int] = []

    season, episodes, position = parse_episode(text)
    if position is not None:
        cut.append(position)

    languages: list[str] = []
    remaining = text
    for label, regex in _LANG_RE:
        match = regex.search(remaining)
        if match:
            languages.append(label)
            cut.append(match.start())
            remaining = regex.sub(lambda m: " " * len(m.group(0)), remaining)

    values: dict[str, str | None] = {}
    for key, patterns in (
        ("resolution", _RES_RE),
        ("source", _SRC_RE),
        ("video_codec", _VID_RE),
        ("audio_codec", _AUD_RE),
        ("hdr", _HDR_RE),
    ):
        values[key], start = _first(patterns, text)
        # « web » seul peut appartenir au titre (« Madame Web ») : ne coupe pas.
        if start is not None and not (
            key == "source" and text[start : start + 4].lower() == "web "
        ):
            cut.append(start)

    # Le titre s'arrête au premier marqueur, « UHD » compris.
    cut += [match.start() for _, regex in _RES_RE if (match := regex.search(text))]

    year = None
    years = list(_YEAR_RE.finditer(text))
    # Un nombre en tête fait partie du titre (« 1917 », « 2001 »).
    candidates = [m for m in years if m.start() > 0]
    if candidates:
        limit = min(cut) if cut else len(text)
        before = [m for m in candidates if m.start() <= limit]
        chosen = before[-1] if before else candidates[-1]
        year = int(chosen.group(1))
        cut.append(chosen.start())

    title_end = min(cut) if cut else len(text)
    title = re.sub(r"[._]+", " ", text[:title_end])
    title = re.sub(r"\s*[\[\(\-]+\s*$", "", title).strip(" -([")

    group = None
    match = _GROUP_RE.search(text)
    if match and match.group(1).lower() not in _GROUP_STOPWORDS and cut:
        group = match.group(1)

    return ParsedRelease(
        title=title,
        year=year,
        season=season,
        episodes=episodes,
        languages=tuple(languages),
        group=group,
        **values,
    )


def metadata_languages(name: str, audio: str | None = None) -> tuple[str, ...]:
    """Métadonnées déclarées seulement, sans déduire VF de MULTI ou du site."""
    named = parse_release(name).languages
    explicit = parse_release(audio or "").languages
    if not explicit:
        return named
    if explicit == ("MULTI",):
        return tuple(dict.fromkeys((*explicit, *named)))
    return explicit


def has_french_audio(languages: tuple[str, ...]) -> bool:
    """MULTI seul ne garantit pas une piste française."""
    return any(tag in FRENCH_AUDIO_TAGS for tag in languages)


RESOLUTION_ORDER = {"2160p": 0, "1080p": 1, "720p": 2, "480p": 3, None: 4}
SOURCE_ORDER = {
    name: index
    for index, name in enumerate(
        (
            "REMUX",
            "BluRay",
            "WEB-DL",
            "HDLight",
            "BDRip",
            "BRRip",
            "WEBRip",
            "HDRip",
            "HDTV",
            "DVDRip",
            "TVRip",
            "HDCAM",
        )
    )
}
