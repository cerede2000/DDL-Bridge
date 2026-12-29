"""Protocole « fournisseur HTTP isolé » (voir ``docs/PROVIDERS.md``).

``POST /v1/search`` (SearchQuery) → ``{"releases": [...]}``
``POST /v1/recent`` (``{"limit": n}``) → ``{"releases": [...]}``
``POST /v1/links`` (Release) → ``{"candidates": [...]}``
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from ddl_bridge.sdk import (
    Candidate,
    Provider,
    ProviderError,
    Release,
    SearchOutcome,
    SearchQuery,
    valid_candidates,
)

_SDK_11_FIELDS: dict[str, Any] = {
    "language": True,
    "search_title": True,
    "media": {"original_title", "original_language", "english_title", "localized", "provenance"},
}


class RemoteHttpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    token_file: Path | None = None
    link_domains: tuple[str, ...] = ()
    # Le service distant cherche ``search_title`` (protocole du SDK 1.1).
    search_titles: bool = False

    def derived_domains(self) -> list[str]:
        return [urlsplit(self.url).hostname or ""]


class RemoteHttpProvider(Provider):
    config_model = RemoteHttpConfig

    async def _call(self, path: str, payload: dict) -> dict:
        headers = {}
        if self.config.token_file:
            token = self.config.token_file.read_text(encoding="utf-8").strip()
            headers["Authorization"] = f"Bearer {token}"
        response = await self.http.post(
            f"{self.config.url.rstrip('/')}{path}",
            json_body=payload,
            headers=headers,
            follow_redirects=False,
        )
        if response.status != 200:
            raise ProviderError(f"fournisseur distant : HTTP {response.status}")
        return response.json()

    def _parse(self, data: dict) -> list[Release]:
        return [Release.model_validate(item) for item in data.get("releases", [])[:500]]

    async def search(self, query: SearchQuery) -> list[Release] | SearchOutcome:
        # Un service écrit pour le SDK 1.0 reçoit exactement les mêmes champs.
        payload = query.model_dump(
            mode="json", exclude=None if self.config.search_titles else _SDK_11_FIELDS
        )
        data = await self._call("/v1/search", payload)
        if "status" not in data:
            return self._parse(data)
        if data.get("status") == "verification_required":
            # Une réponse exigeant une vérification ne fournit aucune édition.
            return SearchOutcome(status="verification_required")
        return SearchOutcome.model_validate(
            {
                "status": data.get("status", "complete"),
                "releases": self._parse(data),
            }
        )

    async def recent(self, limit: int) -> list[Release]:
        return self._parse(await self._call("/v1/recent", {"limit": limit}))[:limit]

    async def get_links(self, release: Release) -> list[Candidate]:
        data = await self._call("/v1/links", release.model_dump(mode="json"))
        links, refused = valid_candidates(data.get("candidates", [])[:200])
        if refused:
            self.log.warning("%d lien(s) illisible(s) du fournisseur distant", refused)
        return links
