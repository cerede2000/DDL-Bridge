"""Application FastAPI : préfixe de reverse proxy, journal expurgé, CORS."""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from ddl_bridge import __version__
from ddl_bridge.api import newznab, ops, stremio
from ddl_bridge.logging_setup import redact
from ddl_bridge.services import Services

log = logging.getLogger("ddl_bridge.access")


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
    app.include_router(newznab.router)
    app.include_router(stremio.router)
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "HEAD"], allow_headers=["*"]
    )
    prefix = services.settings.path_prefix

    @app.middleware("http")
    async def access(request: Request, call_next) -> Response:
        path = request.scope["path"]
        if prefix and (path == prefix or path.startswith(prefix + "/")):
            request.scope["path"] = path[len(prefix) :] or "/"
        started = time.monotonic()
        response = await call_next(request)
        if path not in ("/healthz", "/readyz"):
            log.info(
                "%s %s %d %dms",
                request.method,
                redact(path),
                response.status_code,
                (time.monotonic() - started) * 1000,
            )
        return response

    return app
