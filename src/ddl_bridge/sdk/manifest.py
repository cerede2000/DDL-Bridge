"""Manifeste d'un fournisseur (``manifest.yaml``)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SDK_VERSION = "1.2"  # draft: optional, metadata-only debrid inspection
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
# ``search_titles`` : la source sait chercher ``SearchQuery.search_title``.
CAPABILITIES = frozenset(
    {"search", "recent", "details", "links", "resolve", "search_titles", "debrid_inspection"}
)


class ProviderManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sdk_version: str
    id: str
    name: str
    version: str
    entrypoint: str = "provider:Provider"
    capabilities: tuple[str, ...] = ("search", "links")
    domains: tuple[str, ...] = ()  # domaines fixes ; la configuration peut en ajouter
    timeout_seconds: float = Field(default=10, gt=0, le=60)
    dependencies: tuple[str, ...] = ()  # modules Python requis, jamais installés
    description: str = ""

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not _ID_RE.match(value):
            raise ValueError("identifiant invalide")
        return value

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str) -> str:
        if not _SEMVER_RE.match(value):
            raise ValueError("version semver attendue (X.Y.Z)")
        return value

    @field_validator("capabilities")
    @classmethod
    def _check_capabilities(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        unknown = set(value) - CAPABILITIES
        if unknown:
            raise ValueError(f"capacités inconnues : {sorted(unknown)}")
        return value

    @field_validator("sdk_version")
    @classmethod
    def _check_sdk(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}", value):
            raise ValueError("version SDK majeure.mineure attendue")
        major, minor = map(int, value.split("."))
        supported_major, supported_minor = map(int, SDK_VERSION.split("."))
        if f"{major}.{minor}" != value or major != supported_major or minor > supported_minor:
            raise ValueError(f"SDK {value} incompatible avec {SDK_VERSION}")
        return str(value)

    @model_validator(mode="after")
    def _check_inspection_version(self) -> ProviderManifest:
        if "debrid_inspection" in self.capabilities and self.sdk_version != "1.2":
            raise ValueError("debrid_inspection requires SDK 1.2")
        return self

    @classmethod
    def load(cls, path: Path) -> ProviderManifest:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
