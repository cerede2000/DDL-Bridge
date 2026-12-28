"""Profils de filtrage (``/config/profiles.yaml``). Le cache est isolé par profil."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ddl_bridge.parsing.release import has_french_audio
from ddl_bridge.sdk.contracts import Release


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = "default"
    require_french_audio: bool = False
    languages: tuple[str, ...] = ()  # vide : toutes
    resolutions: tuple[str, ...] = ()  # vide : toutes
    providers: tuple[str, ...] = ()  # vide : tous
    max_size_gb: float = Field(default=0, ge=0, allow_inf_nan=False)

    def reject_reason(self, release: Release) -> str | None:
        """Premier critère éliminatoire, dans un ordre stable."""
        if self.require_french_audio and not has_french_audio(release.languages):
            return "langue_audio_fr"
        if self.languages and not set(self.languages) & set(release.languages):
            return "langue"
        if self.resolutions and release.resolution not in self.resolutions:
            return "resolution"
        if self.max_size_gb and release.size and release.size > self.max_size_gb * 1024**3:
            return "taille"
        return None

    def accepts(self, release: Release) -> bool:
        return self.reject_reason(release) is None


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
    return profiles


def load_profiles(config_dir: Path) -> dict[str, Profile]:
    path = config_dir / "profiles.yaml"
    return parse_profiles(path.read_bytes() if path.is_file() else None)
