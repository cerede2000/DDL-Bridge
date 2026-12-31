"""Manifeste d'un fournisseur (``manifest.yaml``)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# 1.1 : rendu, langue et titres de recherche. 1.2 : sorties ``stream`` et
# ``download``, préqualification ``debrid_inspection``. 1.3 : fonctions communes de
# nommage (``sdk.naming``), titres dans une langue sans région. 2.0 : façade
# ``context.solver`` (turnsolver) ; les plugins 1.x fonctionnent sans changement.
SDK_VERSION = "2.0"
# Dernière mineure de chaque majeure encore prise en charge.
_SUPPORTED = {1: 3, 2: 0}
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
# Majeure et mineure obligatoires, correctif facultatif, sans zéro de tête.
_SDK_RE = re.compile(r"^(0|[1-9]\d{0,3})\.(0|[1-9]\d{0,3})(\.(0|[1-9]\d{0,3}))?$")
# ``search_titles`` : la source sait chercher ``SearchQuery.search_title``.
# ``stream`` et ``download`` : les sorties que la source alimente ; sans aucune
# des deux, elle alimente les deux, comme avant. ``debrid_inspection`` : la source
# demande à vérifier des fichiers par le noyau ; l'administrateur doit l'autoriser.
OUTPUTS = ("stream", "download")
INSPECTION = "debrid_inspection"
CAPABILITIES = frozenset(
    {"search", "recent", "details", "links", "resolve", "search_titles", INSPECTION, *OUTPUTS}
)


def _sdk_version(value: str) -> tuple[int, int]:
    major, minor = value.split(".")[:2]
    return int(major), int(minor)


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

    @property
    def outputs(self) -> frozenset[str]:
        return frozenset(self.capabilities) & frozenset(OUTPUTS) or frozenset(OUTPUTS)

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
        """Majeure et mineure déjà prises en charge : un fournisseur écrit pour
        une version plus récente attend des capacités absentes d'ici."""
        match = _SDK_RE.match(value)
        if match is None:
            raise ValueError("sdk_version attendue : X.Y ou X.Y.Z")
        minor = _SUPPORTED.get(int(match[1]))
        if minor is None or int(match[2]) > minor:
            raise ValueError(f"SDK {value} incompatible avec {SDK_VERSION}")
        return value

    @model_validator(mode="after")
    def _check_new_capabilities(self) -> ProviderManifest:
        declared = set(self.capabilities) & {*OUTPUTS, INSPECTION}
        if declared and _sdk_version(self.sdk_version) < (1, 2):
            raise ValueError(f"les capacités {sorted(declared)} demandent le SDK 1.2")
        return self

    @classmethod
    def load(cls, path: Path) -> ProviderManifest:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
