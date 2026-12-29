"""Plugin d'essai : lit par ``context.renderer`` une page écrite en JavaScript."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict

from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.providers.builtin.common import release_from_name
from ddl_bridge.sdk import Candidate, HealthStatus, Provider, ProviderError, Release, SearchQuery


class LabConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str


class LabJsProvider(Provider):
    config_model = LabConfig

    async def search(self, query: SearchQuery) -> list[Release]:
        # La requête directe d'abord ; la page ne contient rien sans JavaScript.
        self.http.clear_cookies()  # le rendu n'accepte qu'un GET anonyme
        direct = await self.http.get(self.config.url)
        if "data-release=" in direct.text():
            raise ProviderError("la page d'essai devrait exiger JavaScript")
        page = await self.context.renderer.render(direct)
        if not page.ok:
            return []  # le bridge a déjà retenu la cause
        wanted = list(query.media.all_titles()) if query.media else []
        if query.text:
            wanted.append(query.text)
        titles = {normalize_title(t) for t in wanted if t}
        releases = [
            release_from_name(name, name)
            for name in re.findall(r'data-release="([^"]+)"', page.text())
        ]
        return [r for r in releases if normalize_title(r.title) in titles]

    async def get_links(self, release: Release) -> list[Candidate]:
        # Hébergeur fictif du mode démonstration : jamais contacté.
        return [Candidate(url=f"https://hoster.demo.invalid/lab/{release.name}.mkv")]

    async def healthcheck(self) -> HealthStatus:
        return HealthStatus(ok=True)
