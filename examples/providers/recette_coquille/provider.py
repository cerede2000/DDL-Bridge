"""Page intermédiaire à coquille JavaScript : le chemin de résolution à reprendre
dans un plugin réel. Données fictives seulement.

Une page n'est confiée au navigateur que si tout ceci est vrai :

1. GET anonyme réussi (200, HTML complet) par le client du contexte ;
2. aucune destination exploitable dans la réponse directe ;
3. signature positive de la coquille, pour cette édition ;
4. ``renderer.capability`` l'autorise (domaines et ``render_pages``).

Le SDK reste seul maître du navigateur : limites, délai, DNS, filtre de sortie.
Le résultat n'est accepté que s'il décrit la même édition, à la même révision.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from ddl_bridge.sdk import (
    Candidate,
    InteractionRequired,
    InteractionSignal,
    MediaType,
    OperationSignal,
    Provider,
    ProviderOperationError,
    Release,
    RenderFailure,
    Resolution,
    ResolutionState,
    SearchQuery,
    parse_retry_after,
)

RENDERED = "rendu-js"  # absent du HTML initial, écrit par le script de la page
TEST_TOKEN = "XXXX.DUMMY.TOKEN.XXXX"  # noqa: S105 - jeton factice public
VERIFICATION = re.compile(r"cf-turnstile|g-recaptcha|h-captcha", re.IGNORECASE)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str
    hoster: str = "hoster.invalid"  # « .invalid » : aucun téléchargement possible

    def derived_domains(self) -> list[str]:
        return [urlsplit(self.base_url).hostname or ""]


class Page(HTMLParser):
    """La coquille, le bloc rendu et la destination, sans exécuter quoi que ce soit."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.shell: str | None = None
        self.block: dict[str, str] = {}
        self.grid = False
        self.destinations: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        data = {key: value or "" for key, value in attrs}
        if data.get("id") == "recette-shell":
            self.shell = data.get("data-edition")
        if "data-rendered" in data:
            self.block = data
        if data.get("id") == "liens":
            self.grid = True
        if tag == "a" and data.get("id") == "destination" and data.get("href"):
            self.destinations.append(data["href"])


class RecetteCoquille(Provider):
    config_model = Config

    async def search(self, query: SearchQuery) -> list[Release]:
        self.http.clear_cookies()
        response = await self.http.get(f"{self.config.base_url}/catalogue.json")
        if response.status == 429:
            raise ProviderOperationError(
                OperationSignal(
                    stage="search",
                    reason="rate_limited",
                    http_status=429,
                    retry_after=parse_retry_after(response.headers.get("retry-after")),
                )
            )
        if response.status != 200:
            raise ProviderOperationError(
                OperationSignal(stage="search", reason="http_error", http_status=response.status)
            )
        return [
            Release(
                ref=row["ref"],
                name=row["name"],
                title=row["title"],
                type=MediaType.SERIES,
                season=row["season"],
                episodes=(row["episode"],),
                languages=("FRENCH",),
                resolution="1080p",
                source="WEB-DL",
                video_codec="x264",
                group="REC",
                size=row["size"],
                page_url=row["page"],
                data={"page": row["page"], "revision": row["revision"]},
            )
            for row in response.json()["releases"]
        ]

    async def get_links(self, release: Release) -> list[Candidate]:
        return [Candidate(url=release.data["page"], filename=f"{release.name}.mkv")]

    async def resolve(self, release: Release, candidate: Candidate) -> Resolution:
        """Un GET direct, au plus un rendu, aucune boucle."""
        self.http.clear_cookies()  # le navigateur n'aura aucun cookie
        page = await self.http.get(candidate.url)
        if page.status in (404, 410):  # destination disparue, pas un défi
            return Resolution(state=ResolutionState.UNAVAILABLE, detail=f"http_{page.status}")
        if page.status == 429:
            raise ProviderOperationError(
                OperationSignal(
                    stage="resolve",
                    reason="rate_limited",
                    http_status=429,
                    retry_after=parse_retry_after(page.headers.get("retry-after")),
                )
            )
        if page.status != 200 or page.truncated or page.content_type != "text/html":
            raise ProviderOperationError(
                OperationSignal(stage="resolve", reason="http_error", http_status=page.status)
            )
        source = page.text()
        direct = Page(source)
        if direct.destinations:  # rien à exécuter : pas de navigateur
            if VERIFICATION.search(source):  # un lien derrière un défi reste un défi
                raise self._human_verification()
            if direct.shell not in (None, release.ref):
                return Resolution(state=ResolutionState.ERROR, detail="contrat_modifie")
            return self._destination(release, direct.destinations)
        if direct.shell != release.ref or urlsplit(page.url).path != urlsplit(candidate.url).path:
            return Resolution(state=ResolutionState.EXTERNAL, detail="signature_absente")

        renderer = self.context.renderer
        if renderer is None:
            raise self._render_failed(RenderFailure.DISABLED, page.status)
        capability = await renderer.capability(page.url)
        if not capability.allowed:
            raise self._render_failed(capability.reason, page.status)
        rendered = await renderer.render(page)  # l'objet Fetched d'origine
        if rendered.failure == RenderFailure.HUMAN_VERIFICATION:
            raise self._human_verification()
        if not rendered.ok:
            raise self._render_failed(rendered.failure, page.status, rendered.retry_after)
        return self._accept(release, source, page.url, rendered.final_url or "", rendered.text())

    def _accept(self, release, source, asked: str, final: str, html: str) -> Resolution:
        """Même page, même édition, même révision ; sinon aucune substitution."""
        page = Page(html)
        if urlsplit(final)[:3] != urlsplit(asked)[:3]:
            return Resolution(state=ResolutionState.ERROR, detail="page_differente")
        if page.block.get("data-rendered") != RENDERED or RENDERED in source:
            return Resolution(state=ResolutionState.EXTERNAL, detail="javascript_non_execute")
        expected = {
            "data-edition": release.ref,
            "data-revision": str(release.data["revision"]),
            "data-season": str(release.season),
            "data-episode": str(release.episodes[0]),
            "data-type": "episode",
        }
        if page.shell != release.ref or any(
            page.block.get(key) != value for key, value in expected.items()
        ):
            return Resolution(state=ResolutionState.ERROR, detail="contrat_modifie")
        if "cf-turnstile" in source and page.block.get("data-turnstile") != TEST_TOKEN:
            return Resolution(state=ResolutionState.ERROR, detail="verdict_turnstile_absent")
        if not page.destinations:
            detail = "grille_vide" if page.grid else "destination_absente"
            return Resolution(state=ResolutionState.UNAVAILABLE, detail=detail)
        return self._destination(release, page.destinations)

    def _destination(self, release: Release, found: list[str]) -> Resolution:
        url = found[0]
        parts = urlsplit(url)
        if (
            len(set(found)) != 1
            or parts.scheme != "https"
            or parts.hostname != self.config.hoster
            or parts.path.rsplit("/", 1)[-1] != f"{release.name}.mkv"
        ):
            return Resolution(state=ResolutionState.ERROR, detail="destination_inattendue")
        return Resolution(state=ResolutionState.HOSTER_LINK, url=url, size=release.size)

    @staticmethod
    def _human_verification() -> InteractionRequired:
        return InteractionRequired(
            InteractionSignal(stage="resolve", reason="human_verification", http_status=200)
        )

    @staticmethod
    def _render_failed(failure, status: int, retry_after: float | None = None):
        return ProviderOperationError(
            OperationSignal(
                stage="resolve",
                reason="render_failed",
                render_failure=failure,
                http_status=status,
                retry_after=retry_after,
            )
        )
