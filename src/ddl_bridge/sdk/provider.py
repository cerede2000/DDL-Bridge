"""Interface qu'un fournisseur doit implémenter.

Un plugin Python importé est du code de confiance : il n'est pas isolé. Pour du
code tiers non relu, utiliser le fournisseur ``remote_http``.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel

from ddl_bridge.sdk.contracts import (
    Candidate,
    InteractionSignal,
    Release,
    Resolution,
    SearchOutcome,
    SearchQuery,
)

if TYPE_CHECKING:
    from ddl_bridge.net.http import SafeHttp


class ProviderError(Exception):
    """Erreur fonctionnelle d'un fournisseur ; le message ne contient pas de secret."""


class InteractionRequired(ProviderError):
    """À lever au lieu d'une liste vide quand le service exige une action officielle."""

    def __init__(self, signal: InteractionSignal) -> None:
        super().__init__(signal.reason)
        self.signal = signal


@dataclass
class HealthStatus:
    ok: bool
    detail: str = ""


@dataclass
class ProviderContext:
    provider_id: str
    config: Any
    http: SafeHttp  # limité aux domaines autorisés, session isolée
    logger: logging.Logger


class NoConfig(BaseModel):
    pass


class Provider(ABC):
    #: Modèle Pydantic de la section ``config`` de l'instance.
    config_model: ClassVar[type[BaseModel]] = NoConfig

    def __init__(self, context: ProviderContext) -> None:
        self.context = context
        self.config = context.config
        self.http = context.http
        self.log = context.logger

    async def initialize(self) -> None:
        """Appelé une fois au démarrage."""

    @abstractmethod
    async def search(self, query: SearchQuery) -> list[Release] | SearchOutcome:
        """Métadonnées candidates, ou bilan explicite. Le moteur revérifie
        titre, année, épisode et qualification, indépendamment de la source."""

    async def recent(self, limit: int) -> list[Release]:
        """Nouveautés pour le flux RSS (capacité ``recent``)."""
        return []

    async def details(self, release: Release) -> Release:
        return release

    @abstractmethod
    async def get_links(self, release: Release) -> list[Candidate]:
        """Liens de la release, sans résolution coûteuse."""

    async def resolve(self, release: Release, candidate: Candidate) -> Candidate | Resolution:
        """Déballage propre au fournisseur (API officielle). Par défaut : inchangé."""
        return candidate

    async def healthcheck(self) -> HealthStatus:
        return HealthStatus(ok=True)

    async def close(self) -> None:
        """Libère les ressources."""
