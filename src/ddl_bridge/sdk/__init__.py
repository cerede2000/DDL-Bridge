"""SDK fournisseur versionné. Seul ce module est à importer par un plugin."""

from ddl_bridge.net.http import Fetched, RateLimited, SafeHttp, parse_retry_after
from ddl_bridge.sdk.contracts import (
    Candidate,
    InteractionResume,
    InteractionSignal,
    LinkDelivery,
    Media,
    MediaType,
    OperationSignal,
    Release,
    Resolution,
    ResolutionState,
    SearchOutcome,
    SearchQuery,
    valid_candidates,
)
from ddl_bridge.sdk.debrid import (
    DebridInspector,
    DebridSource,
    Inspection,
    InspectionFile,
    InspectionIntent,
    InspectionState,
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
    ProviderOperationError,
)
from ddl_bridge.sdk.rendering import PageRenderer, RenderCapability, RenderFailure, RenderResult

__all__ = [
    "SDK_VERSION",
    "Candidate",
    "DebridInspector",
    "DebridSource",
    "Fetched",
    "HealthStatus",
    "Inspection",
    "InspectionFile",
    "InspectionIntent",
    "InspectionState",
    "InteractionRequired",
    "InteractionResume",
    "InteractionSignal",
    "LinkDelivery",
    "Media",
    "MediaType",
    "OperationSignal",
    "PageRenderer",
    "Provider",
    "ProviderContext",
    "ProviderError",
    "ProviderManifest",
    "ProviderOperationError",
    "RateLimited",
    "Release",
    "RenderCapability",
    "RenderFailure",
    "RenderResult",
    "Resolution",
    "ResolutionState",
    "SafeHttp",
    "SearchOutcome",
    "SearchQuery",
    "contradiction",
    "edition_key",
    "parse_retry_after",
    "release_identity",
    "substituted",
    "valid_candidates",
]
