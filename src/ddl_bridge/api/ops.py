"""Santé, version, diagnostic privé et fiche de release."""

from __future__ import annotations

import base64
import html
import time

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from ddl_bridge import __revision__, __version__
from ddl_bridge.integrations.debrid_service import profile_allows
from ddl_bridge.sdk import SDK_VERSION, Resolution, ResolutionState
from ddl_bridge.services import Services, accept_download, one_package_per_hoster

router = APIRouter()


@router.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> Response:
    """Prêt si la base répond. Une panne externe ne rend pas le service non prêt."""
    services: Services = request.app.state.services
    try:
        services.db.fetchone("SELECT 1")
    except Exception:
        return JSONResponse({"status": "database"}, status_code=503)
    return JSONResponse({"status": "ready", "providers": len(services.registry.instances)})


@router.get("/version")
async def version() -> dict:
    return {"version": __version__, "revision": __revision__}


def _authorized(request: Request) -> bool:
    """``X-Api-Key`` ou Basic ; mêmes limites d'essais que la console."""
    key = request.headers.get("x-api-key")
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if key is None and scheme.lower() == "basic":
        try:
            _, _, key = base64.b64decode(value).decode().partition(":")
        except ValueError:
            return False
    return key is not None and request.app.state.admin.verify(request, key)


def _unauthorized() -> Response:
    return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="ddl-bridge"'})


async def _report(services: Services) -> dict:
    providers = []
    for instance in services.registry.instances.values():
        last = services.engine.last_reports.get(instance.id)
        providers.append(
            {
                "id": instance.id,
                "type": instance.type,
                "healthy": instance.healthy,
                "version": instance.manifest.version,
                "allow_http2": instance.http.allow_http2,
                "allow_render": instance.allow_render,
                "last_operation": services.resolver.last_operation.get(instance.id),
                "last_http_response": instance.http.last_response,
                "detail": instance.detail,
                "last_search": last.public() if last else None,
                "circuit_breaker": services.engine.breaker.state(instance.id),
                "metrics": services.engine.metrics.provider(instance.id).snapshot(),
                "resolutions": dict(services.resolver.stats.get(instance.id, {})),
                "resolutions_scope": "cumulative_since_start_or_reload",
            }
        )
    return {
        "version": __version__,
        "uptime_seconds": int(time.time() - services.started_at),
        "providers": providers,
        "provider_errors": services.registry.errors,
        "search": services.engine.metrics.totals(),
        "cache": services.engine.cache.statistics(),
        "config_reload": services.config_reload,
        "excluded_candidates": dict(services.excluded),
        "last_qualification": services.last_qualification,
        "link_delivery": services.rdt is not None,
        "grab_supported": services.known_download_policy().allowed,
        "renderer": services.renderer.enabled,
        "sdk_version": SDK_VERSION,
        "rendering": {
            **services.renderer.status(),
            "providers": {
                i.id: services.renderer.provider_status(i.renderer)
                for i in services.registry.instances.values()
            },
        },
        "deliveries": [
            {
                "release": d.release_id[:8],
                "title": d.title,
                "state": d.state,
                "detail": d.detail,
                "attempts": d.attempts,
                "post_attempts": d.post_attempts,
            }
            for d in services.delivery.list(50)
        ],
    }


@router.get("/diagnostics.json")
async def diagnostics_json(request: Request) -> Response:
    services: Services = request.app.state.services
    if not _authorized(request):
        return _unauthorized()
    return JSONResponse(await _report(services), headers={"Cache-Control": "no-store"})


def _table(rows: list[list[object]], header: list[str]) -> str:
    cells = "".join(f"<th>{html.escape(h)}</th>" for h in header)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in row) + "</tr>" for row in rows
    )
    return f"<table><tr>{cells}</tr>{body}</table>"


@router.get("/diagnostics")
async def diagnostics(request: Request) -> Response:
    services: Services = request.app.state.services
    if not _authorized(request):
        return _unauthorized()
    report = await _report(services)
    providers = [
        [
            p["id"],
            "ok" if p["healthy"] else p["detail"],
            (p["last_search"] or {}).get("duration_ms", ""),
            (p["last_search"] or {}).get("kept", ""),
            (p["last_search"] or {}).get("rejected", ""),
            p["resolutions"],
        ]
        for p in report["providers"]
    ]
    deliveries = [
        [d["title"], d["state"], d["detail"], d["attempts"]] for d in report["deliveries"]
    ]
    page = (
        "<!doctype html><meta charset='utf-8'><title>DDL Bridge — diagnostic</title>"
        "<style>body{font:14px system-ui;margin:2rem}table{border-collapse:collapse;margin:1rem 0}"
        "td,th{border:1px solid #999;padding:4px 8px;text-align:left}</style>"
        f"<h1>DDL Bridge FR {html.escape(__version__)}</h1><h2>Fournisseurs</h2>"
        + _table(providers, ["Source", "État", "ms", "Retenus", "Rejets", "Résolutions"])
        + f"<p>Candidats exclus : {html.escape(str(report['excluded_candidates']))}</p>"
        + f"<p>Erreurs de chargement : {html.escape(str(report['provider_errors']))}</p>"
        + "<h2>Remises RDT</h2>"
        + _table(deliveries, ["Release", "État", "Détail", "Essais"])
    )
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@router.get("/diagnostics/releases/{release_id}/links")
async def links(release_id: str, request: Request) -> Response:
    """Saisie manuelle dans la page « Waiting for links » de RDT."""
    services: Services = request.app.state.services
    if not _authorized(request):
        return _unauthorized()
    item = services.engine.load(release_id) or _by_prefix(services, release_id)
    if item is None:
        return Response(status_code=404)
    # Les filtres sont ceux sous lesquels la release a été demandée.
    row = services.db.fetchone(
        "SELECT profile FROM posts WHERE release_id = ? ORDER BY created_at DESC LIMIT 1",
        (item.id,),
    )
    profile = services.profiles.get(row["profile"]) if row else services.arr_profile
    if profile is None or not services.engine.admits(profile, item, output="download"):
        reason = "profil_supprime" if profile is None else "release_hors_profil_ou_substituee"
        return Response(reason, status_code=410, media_type="text/plain")
    policy = await services.download_policy()
    accept = accept_download(policy)

    def exportable(resolution: Resolution) -> tuple[str, bool]:
        if resolution.via:  # un lien virtuel ne sort pas : RDT seul le reçoit
            return "lien_virtuel_non_exporte", False
        return accept(resolution) if accept else ("", False)

    with profile_allows(profile):
        result = await services.resolver.qualify(
            services.siblings(item, profile),
            frozenset({ResolutionState.HOSTER_LINK}),
            # Diagnostic : on veut le vrai lien, pas un verdict d'une recherche
            # écourtée resté en cache (cf. le grab /nzb et UNRETAINED, pipeline).
            fresh=True,
            accept=exportable,
        )
    text = "\n".join(one_package_per_hoster(result, services.hoster_directory()))
    return Response(text, media_type="text/plain", headers={"Cache-Control": "no-store"})


def _by_prefix(services: Services, prefix: str):
    if len(prefix) < 8 or not prefix.isalnum():
        return None
    row = services.db.fetchone("SELECT id FROM releases WHERE id LIKE ?", (prefix + "%",))
    return services.engine.load(row["id"]) if row else None


@router.get("/releases/{profile}/{release_id}")
async def release_page(profile: str, release_id: str, request: Request) -> Response:
    """Fiche stable désignée par ``x-ddl-post``. Elle ne contient aucun lien."""
    services: Services = request.app.state.services
    item = services.engine.load(release_id)
    if item is None:
        return Response(status_code=404)
    return HTMLResponse(
        "<!doctype html><meta charset='utf-8'><title>DDL Bridge</title>"
        f"<h1>{html.escape(item.release.name)}</h1><p>Release suivie par DDL Bridge FR.</p>"
    )
