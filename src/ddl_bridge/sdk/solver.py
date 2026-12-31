"""Contrat de la façade solver (turnsolver) exposée aux plugins (SDK 2.0).

Un plugin n'appelle jamais turnsolver lui-même : il passe par ``context.solver``,
qui est ``None`` quand le solver n'est pas configuré.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from ddl_bridge.net.http import Fetched
from ddl_bridge.sdk.rendering import RenderCapability, RenderResult


class SolverError(Exception):
    """Échec typé d'un appel au solver. ``reason`` est un code court, sans
    adresse, identifiant ni texte venu du service : il peut être journalisé."""

    def __init__(self, reason: str, status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status  # statut HTTP du solver, s'il a répondu


@dataclass(frozen=True)
class ResolvedLink:
    """Résolution d'un lien protégé. En échec, ``error`` est renseigné et
    ``resolved_url`` reprend le lien demandé : toujours tester ``ok``."""

    resolved_url: str = field(repr=False)
    cached: bool = False
    cache_source: str | None = None  # « local » ou « remote »
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class TurnsolverResponse:
    """Réponse ``/v1`` : ce que le solver a obtenu du site. Privée au plugin."""

    url: str = field(repr=False)
    status: int | None
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    html: str = field(default="", repr=False)
    cookies: list[dict[str, Any]] = field(default_factory=list, repr=False)
    user_agent: str = field(default="", repr=False)
    # Vrai quand un navigateur a servi : la page a alors été exécutée. Faux : le
    # chemin rapide a suffi, sans JavaScript.
    challenge_solved: bool = False


class SolverService(Protocol):
    """Façade solver d'une instance de fournisseur. Elle demande
    ``allow_render`` sur l'instance."""

    async def render(self, source: Fetched) -> RenderResult:
        """Rendu d'une page déjà lue en HTTP direct (turnsolver ``/v1``).

        Les échecs prévisibles sont rendus dans ``RenderResult.failure``.
        """
        ...

    async def render_capability(self, url: str) -> RenderCapability:
        """Éligibilité au rendu : configuration et DNS, sans contacter le solver."""
        ...

    async def resolve_link(self, url: str, *, disable_cache: bool = False) -> ResolvedLink:
        """Résolution d'un lien protégé (dl-protect, ``/resolve``). Ne lève pas
        d'exception pour un échec prévisible : voir ``ResolvedLink.error``."""
        ...

    async def turnstile_token(
        self, site_url: str, *, site_key: str | None = None, action: str | None = None
    ) -> str:
        """Jeton Turnstile pour ``site_url``, un domaine de l'instance.

        Lève ``SolverError``.
        """
        ...

    async def addon_call(
        self,
        addon: str,
        endpoint: str,
        payload: dict | None = None,
        *,
        method: str = "POST",
        timeout: float = 60.0,
    ) -> dict:
        """Appel générique à un endpoint d'addon turnsolver.

        L'ajout d'un addon à turnsolver ne demande aucune modification ici.
        Lève ``SolverError``.
        """
        ...
