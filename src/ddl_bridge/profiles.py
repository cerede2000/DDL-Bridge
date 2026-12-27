"""Profils de filtrage (``/config/profiles.yaml``). Le cache est isolé par profil."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from ddl_bridge.parsing.release import has_french_audio
from ddl_bridge.sdk.contracts import Release


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = "default"
    require_french_audio: bool = False
    languages: tuple[str, ...] = ()  # vide : toutes
    resolutions: tuple[str, ...] = ()  # vide : toutes
    providers: tuple[str, ...] = ()  # vide : tous
    max_size_gb: float = 0

    def accepts(self, release: Release) -> bool:
        if self.require_french_audio and not has_french_audio(release.languages):
            return False
        if self.languages and not set(self.languages) & set(release.languages):
            return False
        if self.resolutions and release.resolution not in self.resolutions:
            return False
        return not (self.max_size_gb and release.size and release.size > self.max_size_gb * 1024**3)


def load_profiles(config_dir: Path) -> dict[str, Profile]:
    path = config_dir / "profiles.yaml"
    profiles = {"default": Profile()}
    if path.is_file():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for name, values in (data.get("profiles") or {}).items():
            profiles[name] = Profile(id=name, **(values or {}))
    return profiles
