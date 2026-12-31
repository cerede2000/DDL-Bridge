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
    InteractionResume,
    InteractionSignal,
    OperationSignal,
    Release,
    Resolution,
    SearchOutcome,
    SearchQuery,
)

if TYPE_CHECKING:
    from ddl_bridge.net.http import SafeHttp
    from ddl_bridge.sdk.debrid import DebridInspector
    from ddl_bridge.sdk.rendering import PageRenderer
    from ddl_bridge.sdk.solver import SolverService


class ProviderError(Exception):
    """Erreur fonctionnelle d'un fournisseur ; le message ne contient pas de secret."""


class InteractionRequired(ProviderError):
    """À lever au lieu d'une liste vide quand le service exige une action officielle."""

    def __init__(self, signal: InteractionSignal) -> None:
        super().__init__(signal.reason)
        self.signal = signal


class ProviderOperationError(ProviderError):
    """Raise for a typed non-interactive failure instead of returning an empty list."""

    def __init__(self, signal: OperationSignal) -> None:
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
    renderer: PageRenderer | None = None  # SDK 1.1; four positional args remain valid
    debrid: DebridInspector | None = None  # SDK 1.2 draft; disabled until bound by the core
    solver: SolverService | None = None  # SDK 2.0 ; None sans turnsolver configuré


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
        self.renderer = context.renderer
        self.solver = context.solver

    async def initialize(self) -> None:
        """Appelé une fois au démarrage."""

    @abstractmethod
    async def search(self, query: SearchQuery) -> list[Release] | SearchOutcome:
        """Métadonnées candidates, ou bilan explicite. Le moteur revérifie
        titre, année, épisode et qualification, indépendamment de la source."""

    async def resume_search(
        self, query: SearchQuery, request: InteractionResume
    ) -> list[Release] | SearchOutcome:
        """Recontrôler la même recherche après validation officielle."""
        return await self.search(query)

    async def recent(self, limit: int) -> list[Release]:
        """Nouveautés pour le flux RSS (capacité ``recent``)."""
        return []

    async def details(self, release: Release) -> Release:
        return release

    @abstractmethod
    async def get_links(self, release: Release) -> list[Candidate]:
        """Liens de la release, sans résolution coûteuse."""

    async def resume_interaction(
        self, release: Release, request: InteractionResume
    ) -> list[Candidate]:
        """Vérifier la réponse métier dans la session officielle du fournisseur.

        Aucun secret de navigateur n'est transmis. Retourner les candidats de
        cette seule édition si le service confirme l'accès ; sinon lever
        InteractionRequired. Le comportement historique recontrôle get_links.
        """
        return await self.get_links(release)

    async def resolve(self, release: Release, candidate: Candidate) -> Candidate | Resolution:
        """Déballage propre au fournisseur (API officielle). Par défaut : inchangé."""
        return candidate

    async def healthcheck(self) -> HealthStatus:
        return HealthStatus(ok=True)

    async def close(self) -> None:
        """Libère les ressources."""
