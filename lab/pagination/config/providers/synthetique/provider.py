"""Source du banc : des publications inventées, sans aucun média réel.

Les liens désignent un hébergeur pris en charge mais ne sont jamais ouverts.
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, ConfigDict

from ddl_bridge.providers.builtin.common import release_from_name
from ddl_bridge.sdk import Candidate, Provider, Release, Resolution, ResolutionState


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    films: int = 0  # éditions de Sintel (2010)
    episodes: int = 0  # épisodes de Pioneer One, saison 1
    par_episode: int = 0  # éditions de chaque épisode
    qualite: str = "1080p"
    delai_ms: int = 0  # latence d'un appel
    bloquee: bool = False  # ne répond jamais aux liens
    mortes: int = 0  # une version sur « mortes » est indisponible


class Synthetique(Provider):
    config_model = Config

    async def initialize(self) -> None:
        tag = self.context.provider_id.upper().replace("-", "")
        cfg = self.config
        self._releases: list[Release] = []
        for n in range(cfg.films):
            self._add(
                f"f{n}",
                f"Sintel.2010.FRENCH.{cfg.qualite}.WEB-DL.x264-{tag}{n:03d}",
                n,
                imdb_id="tt1727587",
                tmdb_id=45745,
            )
        for episode in range(1, cfg.episodes + 1):
            for n in range(cfg.par_episode):
                self._add(
                    f"e{episode}-{n}",
                    f"Pioneer.One.S01E{episode:02d}.FRENCH.{cfg.qualite}.WEB-DL.x264-{tag}{n:03d}",
                    n,
                    imdb_id="tt1748166",
                )

    def _add(self, ref: str, name: str, n: int, **extra) -> None:
        self._releases.append(
            release_from_name(ref, name, size=1_000_000_000 + n * 7_000_000, **extra)
        )

    async def search(self, query) -> list[Release]:
        await asyncio.sleep(self.config.delai_ms / 1000)
        media = query.media
        if media is not None and media.imdb_id:
            return [r for r in self._releases if r.imdb_id == media.imdb_id]
        titles = [query.text] if query.text else list(media.all_titles()) if media else []
        wanted = [t.lower() for t in titles if t]
        return [r for r in self._releases if r.title.lower() in wanted]

    async def recent(self, limit: int) -> list[Release]:
        """Le flux des nouveautés : Prowlarr, Sonarr et Radarr l'interrogent pour
        essayer l'indexeur, chacun dans ses catégories."""
        if self.config.bloquee:
            return []
        films = [r for r in self._releases if r.season is None][:10]
        return films + [r for r in self._releases if r.season is not None][:10]

    async def get_links(self, release: Release) -> list[Candidate]:
        if self.config.bloquee:
            await asyncio.sleep(3600)
        await asyncio.sleep(self.config.delai_ms / 1000)
        return [Candidate(url=f"https://1fichier.com/?{self.context.provider_id}{release.ref}")]

    async def resolve(self, release: Release, candidate: Candidate):
        if self.config.mortes and int(release.name[-3:]) % self.config.mortes == 0:
            return Resolution(state=ResolutionState.UNAVAILABLE)
        return candidate
