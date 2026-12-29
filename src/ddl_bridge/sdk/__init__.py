"""SDK fournisseur versionné. Seul ce module est à importer par un plugin."""

from ddl_bridge.sdk.contracts import (
    Candidate,
    InteractionResume,
    InteractionSignal,
    LinkDelivery,
    Media,
    MediaType,
    Release,
    Resolution,
    ResolutionState,
    SearchOutcome,
    SearchQuery,
    valid_candidates,
)
from ddl_bridge.sdk.identity import (
    contradiction,
    edition_key,
    release_identity,
    substituted,
)
from ddl_bridge.sdk.manifest import SDK_VERSION, ProviderManifest
from ddl_bridge.sdk.provider import (
    HealthStatus,
    InteractionRequired,
    Provider,
    ProviderContext,
    ProviderError,
)
from ddl_bridge.sdk.render import Renderer, RenderResult, RenderStatus

__all__ = [
    "SDK_VERSION",
    "Candidate",
    "HealthStatus",
    "InteractionRequired",
    "InteractionResume",
    "InteractionSignal",
    "LinkDelivery",
    "Media",
    "MediaType",
    "Provider",
    "ProviderContext",
    "ProviderError",
    "ProviderManifest",
    "Release",
    "RenderResult",
    "RenderStatus",
    "Renderer",
    "Resolution",
    "ResolutionState",
    "SearchOutcome",
    "SearchQuery",
    "contradiction",
    "edition_key",
    "release_identity",
    "substituted",
    "valid_candidates",
]
