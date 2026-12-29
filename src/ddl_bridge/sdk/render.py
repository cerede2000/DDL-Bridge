"""Rendu JavaScript offert aux fournisseurs (SDK 1.1).

Le fournisseur demande une page ; l'adresse du service de rendu, son API, la
concurrence, les délais et le contrôle des domaines restent au bridge. Aucun
cookie ni en-tête de la session du fournisseur n'est transmis au navigateur.

HTTP direct reste la voie normale : ne demander un rendu que pour une page dont
le contenu dépend vraiment de JavaScript.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ddl_bridge.net.http import Fetched


class RenderStatus(StrEnum):
    OK = "ok"
    DISABLED = "disabled"  # service éteint, ou fournisseur sans ``allow_render``
    NOT_ALLOWED = "not_allowed"  # domaine hors de la politique du fournisseur
    UNAVAILABLE = "unavailable"  # service injoignable ou suspendu
    TIMEOUT = "timeout"
    INVALID_RESPONSE = "invalid_response"  # réponse hors du contrat d'API
    ERROR = "error"  # le service a répondu qu'il n'a pas pu charger la page
    INTERACTION_REQUIRED = "interaction_required"  # vérification humaine
    AUTH_REQUIRED = "auth_required"
    FORBIDDEN = "forbidden"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True)
class RenderResult:
    status: RenderStatus
    url: str = ""  # adresse finale, seulement si ``ok``
    html: str = ""
    detail: str = ""  # diagnostic sans URL ni secret

    @property
    def ok(self) -> bool:
        return self.status is RenderStatus.OK


class Renderer(Protocol):
    def available(self) -> bool:
        """Vrai si le service est configuré et cette instance autorisée."""

    def allows(self, url: str) -> bool:
        """Vrai si cette adresse peut être demandée par cette instance."""

    async def render(self, url: str, *, probe: Fetched | None = None) -> RenderResult:
        """Le HTML de ``url`` après exécution de ses scripts.

        ``probe`` : la réponse HTTP directe déjà obtenue pour cette adresse, pour
        ne pas la redemander. Sans elle, le bridge la demande avec le client du
        fournisseur. Un 401, 403, 429 ou une vérification humaine vus à ce moment
        sont rendus tels quels : la page n'est pas confiée au navigateur.
        """


class NoRenderer:
    """Le rendu d'un fournisseur construit sans service de rendu."""

    def available(self) -> bool:
        return False

    def allows(self, url: str) -> bool:
        return False

    async def render(self, url: str, *, probe: Fetched | None = None) -> RenderResult:
        return RenderResult(RenderStatus.DISABLED, detail="rendu_desactive")
