"""Synthetic SDK example. Replace only the schema/parser with the official API."""

from __future__ import annotations

from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel

from ddl_bridge.sdk import (
    Candidate,
    Fetched,
    InteractionRequired,
    InteractionSignal,
    MediaType,
    OperationSignal,
    Provider,
    ProviderOperationError,
    Release,
    RenderFailure,
    SearchQuery,
    parse_retry_after,
)

Stage = Literal["search", "login", "details", "links", "resolve"]


def api_json(response: Fetched, stage: Stage, *, session_expected: bool = False):
    """The fixture assumes errors is a field-keyed object; adapt to verified schema."""
    if response.status == 429:
        raise ProviderOperationError(
            OperationSignal(
                stage=stage,
                reason="rate_limited",
                http_status=429,
                retry_after=parse_retry_after(response.headers.get("retry-after")),
            )
        )
    if response.status == 401 and session_expected:
        raise InteractionRequired(
            InteractionSignal(
                stage=stage,
                reason="session_expired",
                http_status=401,
            )
        )
    if response.status in (401, 403):
        raise ProviderOperationError(
            OperationSignal(
                stage=stage,
                reason="unauthorized" if response.status == 401 else "forbidden",
                http_status=response.status,
            )
        )
    if response.status == 422:
        try:
            data = response.json()
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get("code") == "validation_failed":
            errors = data.get("errors")
            if isinstance(errors, dict) and "turnstileToken" in errors:
                raise InteractionRequired(
                    InteractionSignal(
                        stage=stage,
                        reason="human_verification",
                        http_status=422,
                    )
                )
        raise ProviderOperationError(
            OperationSignal(
                stage=stage,
                reason="validation_failed",
                http_status=422,
            )
        )
    if response.status != 200:
        raise ProviderOperationError(
            OperationSignal(
                stage=stage,
                reason="http_error",
                http_status=response.status,
            )
        )
    try:
        return response.json()
    except ValueError:
        raise ProviderOperationError(
            OperationSignal(
                stage=stage,
                reason="invalid_json",
                http_status=200,
            )
        ) from None


class Config(BaseModel):
    catalog_url: str

    def derived_domains(self) -> list[str]:
        return [urlsplit(self.catalog_url).hostname or ""]


class CatalogHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[dict] = []

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "article" and data.get("data-ref") and data.get("data-title"):
            self.rows.append({"ref": data["data-ref"], "title": data["data-title"]})


class ExampleRender(Provider):
    config_model = Config

    async def search(self, query: SearchQuery) -> list[Release]:
        # The renderer only accepts a cookie-free GET: its browser has no session.
        # Keep account sessions apart, with self.http.session_for_origin(url).
        self.http.clear_cookies()
        response = await self.http.get(self.config.catalog_url)
        if response.content_type == "application/json" or response.status != 200:
            payload = api_json(response, "search")
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise ProviderOperationError(
                    OperationSignal(
                        stage="search",
                        reason="invalid_json",
                        http_status=200,
                    )
                )
            rows = payload["results"]
        else:
            # This exact marker is specific to the controlled fixture; never render
            # an unknown page merely because it was HTTP 200.
            if 'data-catalog-app="javascript"' not in response.text():
                raise ProviderOperationError(
                    OperationSignal(
                        stage="search",
                        reason="http_error",
                        http_status=200,
                    )
                )
            renderer = self.context.renderer
            if renderer is None:  # an old standalone ProviderContext
                raise ProviderOperationError(
                    OperationSignal(
                        stage="search",
                        reason="render_failed",
                        render_failure=RenderFailure.DISABLED,
                    )
                )
            rendered = await renderer.render(response)
            if rendered.failure == RenderFailure.HUMAN_VERIFICATION:
                raise InteractionRequired(
                    InteractionSignal(
                        stage="search",
                        reason="human_verification",
                        http_status=rendered.status or rendered.source_status,
                    )
                )
            if not rendered.ok:
                raise ProviderOperationError(
                    OperationSignal(
                        stage="search",
                        reason="render_failed",
                        render_failure=rendered.failure,
                        http_status=rendered.source_status,
                        retry_after=rendered.retry_after,
                    )
                )
            parser = CatalogHTML()
            parser.feed(rendered.text())
            if not parser.rows:  # missing expected schema is not an authoritative empty catalog
                raise ProviderOperationError(
                    OperationSignal(
                        stage="search",
                        reason="render_failed",
                        http_status=rendered.status,
                    )
                )
            rows = parser.rows
        return [
            Release(ref=row["ref"], title=row["title"], name=row["title"], type=MediaType.MOVIE)
            for row in rows
        ]

    async def get_links(self, release: Release) -> list[Candidate]:
        # Public synthetic example: no real links, login or RDT.
        return []
