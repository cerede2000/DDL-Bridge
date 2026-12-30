"""Profils de filtrage et de classement (``/config/profiles.yaml``).

Ils s'appliquent aux résultats déjà reçus des fournisseurs, dont le cache est
commun à tous les profils. Tout nouveau critère est facultatif : sans lui, un
profil se comporte comme avant.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StrictBool,
    field_validator,
    model_validator,
)

from ddl_bridge.parsing.release import canonical_value, has_french_audio
from ddl_bridge.parsing.traits import traits
from ddl_bridge.sdk.contracts import MediaType, Release

UNKNOWN = "unknown"
MEDIA_VARIANTS = ("movie", "series")
SortCriterion = Literal[
    "language",
    "resolution",
    "source",
    "video_codec",
    "audio_codec",
    "hdr",
    "provider",
    "size_desc",
    "size_asc",
    "score",
]
Policy = Literal["keep", "reject"]

_VOCABULARY: dict[str, tuple[str, ...]] = {
    "video_codec": ("x265", "x264", "AV1", "XviD"),
    "audio_codec": (
        *("TrueHD", "DTS-X", "DTS-HD", "DTS", "EAC3", "AC3"),
        *("AAC", "FLAC", "OPUS", "LPCM", "MP3", "Atmos"),
    ),
    "source": (
        *("REMUX", "BluRay", "BRRip", "BDRip", "WEB-DL", "HDLight", "WEBRip"),
        *("HDRip", "HDTV", "DVDRip", "TVRip", "HDCAM"),
    ),
    "hdr": ("DV", "HDR10+", "HDR10", "HDR", "HLG", "SDR"),
    "resolution": ("2160p", "1080p", "720p", "480p"),
    "language": ("TRUEFRENCH", "VFF", "VFQ", "VFI", "VF2", "VF", "FRENCH", "MULTI", "VOSTFR", "VO"),
}
_ALIASES = {
    "hevc": "x265",
    "h265": "x265",
    "h.265": "x265",
    "h264": "x264",
    "h.264": "x264",
    "avc": "x264",
    "ddp": "EAC3",
    "dd+": "EAC3",
    "dd": "AC3",
    "webdl": "WEB-DL",
    "web": "WEB-DL",
    "bluray": "BluRay",
    "blu-ray": "BluRay",
    "4k": "2160p",
    "uhd": "2160p",
    "dolby vision": "DV",
    "dovi": "DV",
    "hdr10plus": "HDR10+",
}


def _term(kind: str, value: object, *, unknown: bool = False) -> str:
    """La forme de référence d'un mot de profil ; refuse ce qui n'en a pas."""
    text = str(value).strip()
    if unknown and text.lower() == UNKNOWN:
        return UNKNOWN
    wanted = _ALIASES.get(text.lower(), text)
    for known in _VOCABULARY[kind]:
        if known.lower() == wanted.lower():
            return known
    if found := canonical_value(kind, text):
        return found
    raise ValueError(f"valeur inconnue pour {kind} : {text!r}")


class UnknownPolicy(BaseModel):
    """Que faire quand une information n'est pas annoncée.

    Les valeurs par défaut gardent le comportement précédent : une résolution
    ou une langue demandée et absente écarte, une taille absente non.
    """

    model_config = ConfigDict(extra="forbid")

    resolution: Policy = "reject"
    language: Policy = "reject"
    source: Policy = "keep"
    video_codec: Policy = "keep"
    audio_codec: Policy = "keep"
    hdr: Policy = "keep"
    size: Policy = "keep"


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = "default"
    # -- filtres -----------------------------------------------------------
    require_french_audio: bool = False
    languages: tuple[str, ...] = ()  # vide : toutes
    resolutions: tuple[str, ...] = ()  # vide : toutes
    providers: tuple[str, ...] = ()  # vide : tous
    max_size_gb: float = Field(default=0, ge=0, allow_inf_nan=False)
    min_size_gb: float = Field(default=0, ge=0, allow_inf_nan=False)
    video_codecs: tuple[str, ...] = ()
    excluded_video_codecs: tuple[str, ...] = ()
    audio_codecs: tuple[str, ...] = ()
    excluded_audio_codecs: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    excluded_sources: tuple[str, ...] = ()
    hdr: tuple[str, ...] = ()
    excluded_hdr: tuple[str, ...] = ()
    unknown: UnknownPolicy = Field(default_factory=UnknownPolicy)
    exclude_packs: bool = False
    exclude_cam: bool = False  # CAM, TS, TC, screener…
    equivalent_editions: StrictBool = False  # Newznab, avant publication seulement
    # Les opérations de ce profil peuvent-elles préqualifier des fichiers ?
    debrid_inspection: StrictBool = True
    # Faux : aucune source qui demande un en-tête de lecture n'est proposée.
    playback_headers: StrictBool = True
    # -- classement --------------------------------------------------------
    language_order: tuple[str, ...] = ()
    resolution_order: tuple[str, ...] = ()
    source_order: tuple[str, ...] = ()
    video_codec_order: tuple[str, ...] = ()
    audio_codec_order: tuple[str, ...] = ()
    hdr_order: tuple[str, ...] = ()
    provider_priority: tuple[str, ...] = ()
    sort: tuple[SortCriterion, ...] = ()
    # Sans préférence, « quality » garde l'ordre résolution, source, taille ;
    # « neutral » ne privilégie aucune qualité (ordre stable).
    default_ranking: Literal["quality", "neutral"] = "quality"
    # -- limites (0 : aucune) ----------------------------------------------
    max_results: int = Field(default=0, ge=0, le=1000)
    max_per_resolution: int = Field(default=0, ge=0, le=1000)

    _variants: dict[str, Profile] = PrivateAttr(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _one_policy_for_all(cls, data):
        """``unknown: reject`` vaut pour tous les critères."""
        if isinstance(data, dict) and isinstance(data.get("unknown"), str):
            policy = data["unknown"]
            data = {**data, "unknown": dict.fromkeys(UnknownPolicy.model_fields, policy)}
        return data

    @field_validator("video_codecs", "excluded_video_codecs")
    @classmethod
    def _video(cls, values):
        return tuple(_term("video_codec", v) for v in values)

    @field_validator("audio_codecs", "excluded_audio_codecs")
    @classmethod
    def _audio(cls, values):
        return tuple(_term("audio_codec", v) for v in values)

    @field_validator("sources", "excluded_sources")
    @classmethod
    def _sources(cls, values):
        return tuple(_term("source", v) for v in values)

    @field_validator("hdr", "excluded_hdr")
    @classmethod
    def _hdr(cls, values):
        return tuple(_term("hdr", v) for v in values)

    @field_validator("video_codec_order")
    @classmethod
    def _video_order(cls, values):
        return tuple(_term("video_codec", v, unknown=True) for v in values)

    @field_validator("audio_codec_order")
    @classmethod
    def _audio_order(cls, values):
        return tuple(_term("audio_codec", v, unknown=True) for v in values)

    @field_validator("source_order")
    @classmethod
    def _source_order(cls, values):
        return tuple(_term("source", v, unknown=True) for v in values)

    @field_validator("hdr_order")
    @classmethod
    def _hdr_order(cls, values):
        return tuple(_term("hdr", v, unknown=True) for v in values)

    @field_validator("resolution_order")
    @classmethod
    def _resolution_order(cls, values):
        return tuple(_term("resolution", v, unknown=True) for v in values)

    @field_validator("language_order")
    @classmethod
    def _language_order(cls, values):
        return tuple(_term("language", v, unknown=True) for v in values)

    def for_type(self, media_type: MediaType | str | None) -> Profile:
        """La variante « <profil>-movie » ou « <profil>-series » si elle existe."""
        return self._variants.get(str(media_type), self) if media_type else self

    @property
    def variants(self) -> dict[str, Profile]:
        return self._variants

    def rejections(self, release: Release) -> list[str]:
        """Tous les critères éliminatoires, dans un ordre stable."""
        return list(self._rejections(release))

    def reject_reason(self, release: Release) -> str | None:
        return next(self._rejections(release), None)

    def accepts(self, release: Release) -> bool:
        return self.reject_reason(release) is None

    def _rejections(self, release: Release):
        if self.require_french_audio and not has_french_audio(release.languages):
            yield "langue_audio_fr"
        if self.languages and not set(self.languages) & set(release.languages):
            if release.languages or self.unknown.language == "reject":
                yield "langue"
        if self.resolutions and release.resolution not in self.resolutions:
            if release.resolution or self.unknown.resolution == "reject":
                yield "resolution"
        found = traits(release)
        yield from self._check(
            "source",
            (found.source,) if found.source else (),
            self.sources,
            self.excluded_sources,
            self.unknown.source,
        )
        yield from self._check(
            "codec_video",
            (found.video_codec,) if found.video_codec else (),
            self.video_codecs,
            self.excluded_video_codecs,
            self.unknown.video_codec,
        )
        yield from self._check_audio(found)
        yield from self._check_hdr(found)
        if self.max_size_gb or self.min_size_gb:
            if not release.size:
                if self.unknown.size == "reject":
                    yield "taille_inconnue"
            elif self.max_size_gb and release.size > self.max_size_gb * 1024**3:
                yield "taille"
            elif release.size < self.min_size_gb * 1024**3:
                yield "taille_min"
        if self.exclude_packs and release.type == MediaType.SERIES and not release.episodes:
            yield "pack"
        if self.exclude_cam and found.low_quality:
            yield "cam"

    @staticmethod
    def _check(name, values, allowed, excluded, unknown):
        if not (allowed or excluded):
            return
        if not values:
            if unknown == "reject":
                yield f"{name}_inconnu"
        elif set(values) & set(excluded) or (allowed and not set(values) & set(allowed)):
            yield name

    def _check_audio(self, found):
        if not (self.audio_codecs or self.excluded_audio_codecs):
            return
        formats = set(found.audio)
        if not formats:
            if self.unknown.audio_codec == "reject":
                yield "codec_audio_inconnu"
            return
        # Une release à plusieurs pistes reste lisible tant qu'il en reste une.
        remaining = formats - set(self.excluded_audio_codecs)
        if ("Atmos" in self.excluded_audio_codecs and found.atmos) or not remaining:
            yield "codec_audio"
        elif self.audio_codecs:
            wanted = set(self.audio_codecs)
            if not (remaining & wanted or ("Atmos" in wanted and found.atmos)):
                yield "codec_audio"

    def _check_hdr(self, found):
        if not (self.hdr or self.excluded_hdr):
            return
        formats = set(found.hdr)
        if not formats:
            if self.unknown.hdr == "reject":
                yield "hdr_inconnu"
        # Exclu : la présence suffit. Autorisé : un des formats suffit (un DV
        # avec repli HDR10 reste lisible en HDR10).
        else:
            # « HDR » désigne toute la famille, Dolby Vision compris.
            if formats - {"SDR"}:
                formats.add("HDR")
            if formats & set(self.excluded_hdr) or (self.hdr and not formats & set(self.hdr)):
                yield "hdr"


def parse_profiles(content: bytes | str | None, *, strict: bool = False) -> dict[str, Profile]:
    profiles = {"default": Profile()}
    data = yaml.safe_load(content) if content else None
    if data is None and not strict:
        return profiles
    if not isinstance(data, dict) or set(data) != {"profiles"}:
        raise ValueError("document profiles invalide")
    entries = data["profiles"]
    if not isinstance(entries, dict):
        raise ValueError("profiles doit être un objet")
    for name, values in entries.items():
        if values is None and not strict:
            values = {}
        if not isinstance(name, str) or not name or not isinstance(values, dict):
            raise ValueError("profil invalide")
        profiles[name] = Profile(id=name, **values)
    for name, profile in profiles.items():
        profile._variants = {
            kind: profiles[f"{name}-{kind}"]
            for kind in MEDIA_VARIANTS
            if f"{name}-{kind}" in profiles
        }
    return profiles


def load_profiles(config_dir: Path) -> dict[str, Profile]:
    path = config_dir / "profiles.yaml"
    return parse_profiles(path.read_bytes() if path.is_file() else None)
