"""Application FastAPI : préfixe de reverse proxy, journal expurgé, CORS."""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import Receive, Scope, Send

from ddl_bridge import __version__
from ddl_bridge.admin.routes import router as admin_router
from ddl_bridge.admin.security import AdminSecurity
from ddl_bridge.api import newznab, ops, stremio
from ddl_bridge.logging_setup import redact
from ddl_bridge.services import Services

log = logging.getLogger("ddl_bridge.access")
# Tout autre premier segment est un jeton Stremio (ou une faute de frappe).
_PUBLIC_ROOTS = frozenset(
    {"", "admin", "api", "nzb", "play", "releases", "healthz", "readyz", "version"}
    | {"diagnostics", "diagnostics.json"}
)


# La console n'accepte aucune lecture depuis une autre origine et n'est jamais
# mise en cache, réponses d'erreur comprises.
_ADMIN_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'self'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'; object-src 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


def _is_admin(path: str) -> bool:
    return path == "/admin" or path.startswith("/admin/")


class PublicCORS(CORSMiddleware):
    """CORS ouvert pour les lecteurs Stremio, jamais pour la console."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and _is_admin(scope["path"]):
            await self.app(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)


def loggable_path(path: str) -> str:
    parts = path.split("/")
    if len(parts) > 1 and parts[1] not in _PUBLIC_ROOTS:
        parts[1] = "<jeton>"
    return redact("/".join(parts))


def create_app(services: Services) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await services.start()
        try:
            yield
        finally:
            await services.close()

    app = FastAPI(
        title="DDL Bridge FR",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.services = services
    app.include_router(ops.router)
    if services.settings.admin_ui_enabled:
        # Avant Stremio, dont le premier segment d'URL est un jeton quelconque.
        app.state.admin = AdminSecurity(services)
        app.include_router(admin_router)
    app.include_router(newznab.router)
    app.include_router(stremio.router)
    app.add_middleware(
        PublicCORS, allow_origins=["*"], allow_methods=["GET", "HEAD"], allow_headers=["*"]
    )
    prefix = services.settings.path_prefix

    @app.middleware("http")
    async def access(request: Request, call_next) -> Response:
        path = request.scope["path"]
        if prefix and (path == prefix or path.startswith(prefix + "/")):
            request.scope["path"] = path[len(prefix) :] or "/"
        started = time.monotonic()
        if request.scope["path"] in ("/healthz", "/readyz"):
            response = await call_next(request)
        else:
            async with services.configuration.read():
                response = await call_next(request)
        if _is_admin(request.scope["path"]):
            response.headers.update(_ADMIN_HEADERS)
        if path not in ("/healthz", "/readyz"):
            log.info(
                "%s %s %d %dms",
                request.method,
                loggable_path(request.scope["path"]),
                response.status_code,
                (time.monotonic() - started) * 1000,
            )
        return response

    return app
