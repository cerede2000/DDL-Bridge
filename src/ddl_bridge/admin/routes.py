"""Routes de la console. Toutes les données passent par ``/admin/api`` et
exigent une session ou la clé d'administration ; les écritures exigent en plus
le jeton CSRF, et les destructions une confirmation explicite.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ddl_bridge import __version__
from ddl_bridge.admin import profiles_admin, views
from ddl_bridge.admin.diagnose import DiagnosticRequest, diagnose
from ddl_bridge.admin.redact import scrub
from ddl_bridge.admin.security import (
    COOKIE,
    AdminSecurity,
    Principal,
    check_origin,
    is_https,
)
from ddl_bridge.integrations.rdt import RdtError
from ddl_bridge.manual_browser.client import BrowserError, Lease
from ddl_bridge.manual_browser.protocol import HEIGHT, WIDTH, Input, valid_host
from ddl_bridge.net.http import FetchError
from ddl_bridge.net.safety import BlockedDestination, HostPolicy
from ddl_bridge.sdk import Media, MediaType, Provider, SearchQuery
from ddl_bridge.services import Services

router = APIRouter(prefix="/admin")
STATIC = Path(__file__).parent / "static"
_FILES = {"app.js": "text/javascript", "app.css": "text/css"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(_Strict):
    key: str = Field(max_length=500)


class ProviderTest(_Strict):
    title: str = Field(default="", max_length=200)
    kind: Literal["movie", "series"] = "movie"


class CacheDelete(_Strict):
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: bool = False


class CacheInvalidate(_Strict):
    provider: str = Field(default="", max_length=60)
    media: str = Field(default="", max_length=200)
    everything: bool = False
    confirm: bool = False


class Confirm(_Strict):
    confirm: bool = False


class ProfilesContent(_Strict):
    content: str = Field(max_length=1_048_576)


class ProfilesApply(ProfilesContent):
    base_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: bool = False


class InteractionAction(_Strict):
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    generation: int = Field(ge=0)


class DeliveryRef(_Strict):
    release: str = Field(pattern=r"^[0-9a-f]{32}$")
    profile: str = Field(max_length=80)


def _services(request: Request) -> Services:
    return request.app.state.services


def _security(request: Request) -> AdminSecurity:
    return request.app.state.admin


def _guard(request: Request) -> tuple[Services, AdminSecurity, Principal]:
    security = _security(request)
    return _services(request), security, security.authorize(request)


async def _body[Body: BaseModel](request: Request, model: type[Body]) -> Body:
    """JSON seulement ; une erreur ne recopie jamais la valeur reçue."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise HTTPException(415, "json_attendu")
    raw = await request.body()  # déjà reçu et borné par l'application
    try:
        return model.model_validate(json.loads(raw or b"{}"))
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
        raise HTTPException(400, f"entree_invalide: {', '.join(fields)}") from None
    except (ValueError, RecursionError):
        raise HTTPException(400, "json_invalide") from None


def _confirmed(wanted) -> None:
    if not wanted.confirm:
        raise HTTPException(409, "confirmation_requise")


# -- page et session ------------------------------------------------------


@router.get("")
async def root() -> Response:
    # Relatif : le préfixe du proxy est conservé.
    return RedirectResponse("admin/", status_code=307)


@router.get("/")
async def index() -> Response:
    return FileResponse(STATIC / "index.html", media_type="text/html")


@router.get("/static/{name}")
async def static(name: str) -> Response:
    if name not in _FILES:
        raise HTTPException(404, "inconnu")
    return FileResponse(STATIC / name, media_type=_FILES[name])


@router.post("/api/login")
async def login(request: Request) -> Response:
    services, security = _services(request), _security(request)
    check_origin(request, services)
    wanted = await _body(request, Login)
    security.check_key(request, wanted.key)
    token, session = security.open_session()
    security.audit("connexion", "ok", client=request.client.host if request.client else "?")
    response = JSONResponse({"csrf": session.csrf, "version": __version__})
    response.set_cookie(
        COOKIE,
        token,
        max_age=services.settings.admin_session_ttl,
        # Sans Path : le navigateur retient « …/admin/api » tel qu'il le voit,
        # que le proxy retire ou non un préfixe.
        path=None,
        httponly=True,
        samesite="strict",
        # Un proxy TLS qui n'annonce pas le protocole se voit à l'origine.
        secure=is_https(request) or request.headers.get("origin", "").startswith("https://"),
    )
    return response


@router.get("/api/session")
async def session(request: Request) -> Response:
    security = _security(request)
    security.authorize(request)
    current = security.session(request)
    return JSONResponse({"csrf": current.csrf if current else "", "version": __version__})


@router.post("/api/logout")
async def logout(request: Request) -> Response:
    services, security, principal = _guard(request)
    if services.manual_browser:
        for lease in tuple(services.manual_browser.leases.values()):
            if lease.owner == principal.ident:
                await services.close_browser(lease)
    security.close_session(request)
    security.audit("deconnexion", "ok", principal=principal)
    response = JSONResponse({})
    response.set_cookie(COOKIE, "", max_age=0, path=None, httponly=True, samesite="strict")
    return response


# -- lecture --------------------------------------------------------------


@router.get("/api/dashboard")
async def dashboard(request: Request) -> Response:
    services, _, _ = _guard(request)
    return JSONResponse(views.dashboard(services))


@router.get("/api/providers")
async def providers(request: Request) -> Response:
    services, _, _ = _guard(request)
    return JSONResponse(views.providers(services))


@router.get("/api/cache")
async def cache(
    request: Request,
    provider: str = "",
    media: str = "",
    state: str = "",
    expired: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> Response:
    services, _, _ = _guard(request)
    entries, total = services.engine.cache.entries(
        provider=provider[:60],
        media=media[:200],
        state=state[:20],
        expired=expired,
        limit=min(max(limit, 1), 200),
        offset=min(max(offset, 0), 10**7),
    )
    return JSONResponse(
        {"entries": entries, "total": total, "statistics": services.engine.cache.statistics()}
    )


@router.get("/api/profiles")
async def profiles(request: Request) -> Response:
    services, _, _ = _guard(request)
    return JSONResponse(profiles_admin.effective(services))


@router.get("/api/profiles/compare")
async def compare(request: Request, a: str, b: str) -> Response:
    services, _, _ = _guard(request)
    try:
        return JSONResponse(profiles_admin.compare(services, a, b))
    except ValueError:
        raise HTTPException(404, "profil_inconnu") from None


@router.get("/api/rdt")
async def rdt(request: Request) -> Response:
    services, _, _ = _guard(request)
    return JSONResponse(views.rdt(services))


@router.get("/api/maintenance")
async def maintenance(request: Request) -> Response:
    services, _, _ = _guard(request)
    return JSONResponse(
        {
            "settings": views.settings_summary(services),
            "database": views.database(services),
            "config_reload": services.config_reload,
            "audit": views.audit_log(services),
        }
    )


@router.get("/api/export")
async def export(request: Request) -> Response:
    services, security, principal = _guard(request)
    security.audit("export_diagnostic", "ok", principal=principal)
    return JSONResponse(
        views.export(services),
        headers={"Content-Disposition": 'attachment; filename="ddl-bridge-diagnostic.json"'},
    )


# -- actions --------------------------------------------------------------


@router.post("/api/providers/{name}/test")
async def test_provider(name: str, request: Request) -> Response:
    """Contrôle de santé, puis au besoin une recherche réelle. Aucun lien lu."""
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    wanted = await _body(request, ProviderTest)
    instance = services.registry.instances.get(name)
    if instance is None:
        raise HTTPException(404, "fournisseur_inconnu")
    started = time.monotonic()
    check: dict = {"ok": None, "detail": "sans_controle_propre"}
    # Le contrôle par défaut réussit toujours : il ne prouve rien.
    if type(instance.provider).healthcheck is not Provider.healthcheck:
        try:
            health = await asyncio.wait_for(instance.provider.healthcheck(), instance.timeout)
            check = {"ok": health.ok, "detail": scrub(health.detail)[:200]}
        except TimeoutError:
            check = {"ok": False, "detail": "delai_depasse"}
        except Exception as exc:
            check = {"ok": False, "detail": type(exc).__name__}
    result: dict = {"check": check}
    if title := wanted.title.strip():
        kind = MediaType(wanted.kind)
        query = SearchQuery(media=Media(type=kind, title=title), media_type=kind)
        found = await services.engine.provider_results(instance, query, refresh=True, publish=False)
        found.report.kept = len(found.items)  # aucun profil appliqué ici
        result["search"] = {**found.report.public(), "releases": len(found.items)}
        if check["ok"] is not False:
            check["ok"] = found.report.ok
            check["detail"] = "" if found.report.ok else found.report.error
    check["duration_ms"] = int((time.monotonic() - started) * 1000)
    check["at"] = views.when(time.time())
    instance.stats["check"] = check
    outcome = {True: "ok", False: "echec", None: "non_verifie"}[check["ok"]]
    security.audit("test_fournisseur", outcome, name, principal=principal)
    return JSONResponse(result)


@router.post("/api/renderer/test")
async def test_renderer(request: Request) -> Response:
    """Essai du service de rendu sur une page fabriquée par le bridge : aucune
    adresse n'est saisie ni visitée."""
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    _confirmed(await _body(request, Confirm))
    result = await services.renderer.self_test()
    security.audit("test_rendu", "ok" if result["ok"] else "echec", principal=principal)
    return JSONResponse(result)


@router.post("/api/providers/{name}/reset")
async def reset_breaker(name: str, request: Request) -> Response:
    services, security, principal = _guard(request)
    _confirmed(await _body(request, Confirm))
    if name not in services.registry.instances:
        raise HTTPException(404, "fournisseur_inconnu")
    services.engine.breaker.reset(name)
    services.resolver.forget_failures(name)
    # Une erreur mémorisée ne doit pas survivre à la réinitialisation.
    services.engine.cache.forget_failures(name)
    services.engine.forget_previews()
    security.audit("reinitialisation_coupe_circuit", "ok", name, principal=principal)
    return JSONResponse({"circuit_breaker": services.engine.breaker.state(name)})


@router.post("/api/search")
async def search(request: Request) -> Response:
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    wanted = await _body(request, DiagnosticRequest)
    if security.diagnostics.locked():
        raise HTTPException(429, "diagnostic_en_cours", {"Retry-After": "10"})
    async with security.diagnostics:
        try:
            report = await diagnose(services, wanted)
        except ValueError as exc:
            security.audit("recherche_diagnostic", "refuse", principal=principal)
            raise HTTPException(400, str(exc)[:200]) from None
    security.audit("recherche_diagnostic", "ok", wanted.profile, principal=principal)
    return JSONResponse(report)


@router.post("/api/cache/delete")
async def cache_delete(request: Request) -> Response:
    services, security, principal = _guard(request)
    wanted = await _body(request, CacheDelete)
    _confirmed(wanted)
    removed = services.engine.cache.delete(wanted.key)
    services.engine.forget_previews()
    security.audit("cache_suppression", "ok", wanted.key[:12], principal=principal)
    return JSONResponse({"removed": removed})


@router.post("/api/cache/invalidate")
async def cache_invalidate(request: Request) -> Response:
    """Ciblée par fournisseur ou média ; tout vider demande ``everything``."""
    services, security, principal = _guard(request)
    wanted = await _body(request, CacheInvalidate)
    _confirmed(wanted)
    if wanted.everything:
        removed, target = services.engine.cache.clear(), "tout"
    elif wanted.provider or wanted.media:
        removed = services.engine.cache.invalidate(provider=wanted.provider, media=wanted.media)
        target = f"{wanted.provider} {wanted.media}".strip()
    else:
        raise HTTPException(400, "critere_attendu")
    services.engine.forget_previews()
    security.audit("cache_invalidation", "ok", target, principal=principal)
    return JSONResponse({"removed": removed})


@router.post("/api/cache/purge")
async def cache_purge(request: Request) -> Response:
    """Entrées expirées seulement. Releases, NZB et remises RDT ne sont pas du cache."""
    services, security, principal = _guard(request)
    _confirmed(await _body(request, Confirm))
    removed = services.engine.cache.purge_expired()
    services.engine.forget_previews()
    security.audit("cache_purge_expires", "ok", str(removed), principal=principal)
    return JSONResponse({"removed": removed})


@router.post("/api/profiles/validate")
async def validate_profiles(request: Request) -> Response:
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    wanted = await _body(request, ProfilesContent)
    return JSONResponse(profiles_admin.validate(services, wanted.content))


@router.post("/api/profiles/apply")
async def apply_profiles(request: Request) -> Response:
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    wanted = await _body(request, ProfilesApply)
    _confirmed(wanted)
    report = profiles_admin.validate(services, wanted.content)
    if not report["valid"]:
        security.audit("profils", "refuse", principal=principal)
        return JSONResponse(report, status_code=422)
    try:
        written = profiles_admin.apply(services, wanted.content, wanted.base_hash)
    except profiles_admin.Conflict:
        security.audit("profils", "conflit", principal=principal)
        raise HTTPException(409, "fichier_modifie_entre_temps") from None
    except profiles_admin.ReadOnly:
        security.audit("profils", "lecture_seule", principal=principal)
        raise HTTPException(409, "configuration_en_lecture_seule") from None
    security.audit("profils", "ok", written["backup"], principal=principal)
    return JSONResponse(
        {**written, "applies_within_seconds": 3 * services.settings.config_reload_seconds}
    )


@router.post("/api/rdt/test")
async def rdt_test(request: Request) -> Response:
    """Lecture d'une tâche qui n'existe pas : éprouve l'adresse et la session."""
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    await _body(request, _Strict)
    client = services.delivery.client
    if client is None:
        return JSONResponse({"ok": False, "detail": "remise_desactivee"})
    started = time.monotonic()
    try:
        await client.get_ddl("http://ddl-bridge.invalid/releases/test/0")
        ok, detail = True, ""
    except RdtError as exc:
        ok, detail = False, str(exc)[:200]
    except (FetchError, BlockedDestination, ValueError) as exc:
        ok, detail = False, type(exc).__name__
    security.audit("rdt_test", "ok" if ok else "echec", principal=principal)
    return JSONResponse(
        {"ok": ok, "detail": detail, "duration_ms": int((time.monotonic() - started) * 1000)}
    )


@router.post("/api/rdt/progress")
async def rdt_progress(request: Request) -> Response:
    """Relit une tâche connue. N'envoie rien et ne change pas son état."""
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    wanted = await _body(request, DeliveryRef)
    row = services.db.fetchone(
        "SELECT post_url FROM deliveries WHERE release_id = ? AND profile = ?",
        (wanted.release, wanted.profile),
    )
    client = services.delivery.client
    if row is None or client is None:
        raise HTTPException(404, "remise_inconnue")
    security.audit("rdt_relecture", "ok", wanted.release[:8], principal=principal)
    try:
        item = await client.get_ddl(row["post_url"])
    except (RdtError, FetchError, BlockedDestination, ValueError) as exc:
        return JSONResponse({"found": False, "detail": type(exc).__name__})
    if item is None:
        return JSONResponse({"found": False, "detail": "tache_absente"})
    return JSONResponse(
        {
            "found": True,
            "task_id": item.torrent_id,
            "status": scrub(item.status)[:200],
            "completed": item.completed,
            "downloads": item.downloads,
            "bytes_done": item.bytes_done,
            "bytes_total": item.bytes_total,
        }
    )


@router.get("/api/interactions")
async def interactions(request: Request) -> Response:
    services, _, principal = _guard(request)
    rows = services.interactions.list()
    for row in rows:
        instance = services.registry.get(row["provider"])
        row["browser_configured"] = bool(instance and instance.declared.get("interaction_url"))
        row["title"] = scrub(row["title"])[:300]
        row["current"] = services.interaction_current(row)
        lease = services.manual_browser.lease(row["id"]) if services.manual_browser else None
        row["embedded_browser"] = bool(services.manual_browser and row["browser_configured"])
        row["browser_active"] = bool(lease and services.browser_current(lease))
        row["browser_owned"] = bool(lease and lease.owner == principal.ident)
    return JSONResponse({"interactions": rows})


def _check_browser_owner(
    services: Services, wanted: InteractionAction, principal: Principal, *, opening=False
):
    lease = services.manual_browser.lease(wanted.id) if services.manual_browser else None
    if lease and (opening or lease.owner != principal.ident):
        raise HTTPException(409, "navigateur_occupe")
    return lease


def _browser_lease(services: Services, ident: str, principal: Principal) -> Lease:
    if principal.via != "session":
        raise HTTPException(403, "session_console_requise")
    lease = services.manual_browser.lease(ident) if services.manual_browser else None
    if not lease or lease.owner != principal.ident:
        raise HTTPException(404, "session_navigateur_absente")
    if not services.browser_current(lease) or not lease.ready:
        raise HTTPException(409, "session_navigateur_inactive")
    return lease


@router.post("/api/interactions/browser/open")
async def embedded_open(request: Request) -> Response:
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    if principal.via != "session":
        raise HTTPException(403, "session_console_requise")
    browser = services.manual_browser
    if not browser:
        raise HTTPException(409, "navigateur_desactive")
    wanted = await _body(request, InteractionAction)
    # Hors de la barrière du middleware : le lancement de Chromium dure, et un
    # rechargement en attente aurait bloqué toutes les autres requêtes.
    async with services.configuration.read():
        row = services.interactions.get(wanted.id)
        if not row or not services.interaction_current(row):
            raise HTTPException(409, "interaction_inactive")
        instance = services.registry.get(row["provider"])
        if not instance:
            raise HTTPException(409, "interaction_inactive")
        page = instance.declared.get("interaction_url") or ""
        if not page:
            raise HTTPException(409, "page_officielle_non_configuree")
        host = urlsplit(page).hostname or ""
        hosts = tuple(
            dict.fromkeys((host, *instance.declared.get("interaction_browser_hosts", ())))
        )
        try:
            # Official initial page must also be allowed by the existing SDK policy.
            await HostPolicy(instance.policy.allowed_domains).check_destination(page)
            if any(not valid_host(name) for name in hosts):
                raise BlockedDestination("hote_invalide")
            await asyncio.gather(
                *(HostPolicy((name,)).check_destination(f"https://{name}") for name in hosts)
            )
        except BlockedDestination:
            raise HTTPException(409, "destination_interdite") from None
        fp = services.interaction_fingerprint(instance, row["profile"])
        current = security.session(request)
        if not current:
            raise HTTPException(401, "non_connecte")
        # Reserve in memory before the CAS; never start two browsers for one row.
        try:
            lease = browser.allocate(
                wanted.id,
                wanted.generation + 1,
                principal.ident,
                fp,
                min(row["expires_at"], current.expires_at),
            )
        except BrowserError as exc:
            raise HTTPException(409, str(exc)) from None
        if not services.interactions.open(wanted.id, wanted.generation, fp):
            await browser.close_lease(lease)
            raise HTTPException(409, "interaction_inactive_ou_compte_occupe")
    try:
        await browser.start(lease, page, hosts)
        async with services.configuration.read():
            if not services.browser_current(lease):
                raise BrowserError("interaction_inactive")
    except asyncio.CancelledError:
        await services.close_browser(lease)
        raise
    except (BrowserError, ValueError):
        await services.close_browser(lease)
        raise HTTPException(503, "navigateur_indisponible") from None
    security.audit("navigateur_ouverture", "ok", wanted.id[:8], principal=principal)
    return JSONResponse(
        {
            "generation": lease.generation,
            "width": WIDTH,
            "height": HEIGHT,
            "expires_at": lease.expires_at,
        }
    )


@router.get("/api/interactions/browser/frame")
async def embedded_frame(request: Request, id: str) -> Response:
    services, _, principal = _guard(request)
    lease = _browser_lease(services, id, principal)
    try:
        data = await services.manual_browser.frame(lease)  # type: ignore[union-attr]
        if not services.browser_current(lease):
            raise BrowserError("interaction_inactive")
    except BrowserError:
        raise HTTPException(409, "image_indisponible") from None
    return Response(data, media_type="image/jpeg")


@router.post("/api/interactions/browser/input")
async def embedded_input(request: Request, id: str) -> Response:
    services, _, principal = _guard(request)
    lease = _browser_lease(services, id, principal)
    event = await _body(request, Input)
    try:
        await services.manual_browser.input(lease, event)  # type: ignore[union-attr]
        if not services.browser_current(lease):
            raise BrowserError("interaction_inactive")
    except BrowserError:
        raise HTTPException(409, "operation_navigateur_refusee") from None
    return JSONResponse({"status": "ok"})


@router.post("/api/interactions/browser/close")
async def embedded_close(request: Request) -> Response:
    services, security, principal = _guard(request)
    wanted = await _body(request, InteractionAction)
    lease = _check_browser_owner(services, wanted, principal)
    if not lease or lease.generation != wanted.generation:
        raise HTTPException(409, "session_navigateur_inactive")
    await services.close_browser(lease)
    security.audit("navigateur_fermeture", "ok", wanted.id[:8], principal=principal)
    return JSONResponse({"status": "closed"})


@router.post("/api/interactions/open")
async def open_interaction(request: Request) -> Response:
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    wanted = await _body(request, InteractionAction)
    _check_browser_owner(services, wanted, principal, opening=True)
    row = services.interactions.get(wanted.id)
    if not row or not services.interaction_current(row):
        raise HTTPException(409, "interaction_inactive")
    instance = services.registry.get(row["provider"])
    if not instance:
        raise HTTPException(409, "interaction_inactive")
    url = instance.declared.get("interaction_url", "")
    if not url:
        raise HTTPException(409, "page_officielle_non_configuree")
    try:
        # Aucun accès à une exception SSRF privée et aucune requête HTTP ici.
        await HostPolicy(instance.policy.allowed_domains).check_destination(url)
    except BlockedDestination:
        raise HTTPException(409, "destination_interdite") from None
    if not services.interactions.open(
        wanted.id, wanted.generation, services.interaction_fingerprint(instance, row["profile"])
    ):
        raise HTTPException(409, "interaction_inactive_ou_compte_occupe")
    security.audit("interaction_ouverture", "ok", wanted.id[:8], principal=principal)
    # Seul l'administrateur obtient la page officielle statique. Jamais de
    # cookies, paramètres d'authentification, lien intermédiaire ou de média.
    return JSONResponse({"url": url, "generation": wanted.generation + 1})


@router.post("/api/interactions/skip")
async def skip_interaction(request: Request) -> Response:
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    wanted = await _body(request, InteractionAction)
    lease = _check_browser_owner(services, wanted, principal)
    row = services.interactions.get(wanted.id)
    if not row:
        raise HTTPException(409, "interaction_inactive")
    instance = services.registry.get(row["provider"])
    if lease and lease.generation == wanted.generation and services.manual_browser:
        await services.manual_browser.close_lease(lease)
    if not instance or not services.interactions.skip(
        wanted.id, wanted.generation, services.interaction_fingerprint(instance, row["profile"])
    ):
        raise HTTPException(409, "interaction_inactive")
    security.audit("interaction_passer", "ok", wanted.id[:8], principal=principal)
    return JSONResponse({"status": "skipped"})


@router.post("/api/interactions/resume")
async def resume_interaction(request: Request) -> Response:
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    wanted = await _body(request, InteractionAction)
    lease = _check_browser_owner(services, wanted, principal)
    row = services.interactions.get(wanted.id)
    if not row or not services.interaction_current(row):
        raise HTTPException(409, "interaction_inactive")
    instance = services.registry.get(row["provider"])
    if lease and lease.generation == wanted.generation and services.manual_browser:
        await services.manual_browser.close_lease(lease)
    if not instance or not services.interactions.resume(
        wanted.id, wanted.generation, services.interaction_fingerprint(instance, row["profile"])
    ):
        raise HTTPException(409, "interaction_inactive")
    security.audit("interaction_reprise", "ok", wanted.id[:8], principal=principal)
    return JSONResponse({"status": "resume_requested"})


@router.post("/api/interactions/cancel")
async def cancel_interaction(request: Request) -> Response:
    services, security, principal = _guard(request)
    security.costly.check(principal.ident)
    wanted = await _body(request, InteractionAction)
    lease = _check_browser_owner(services, wanted, principal)
    row = services.interactions.get(wanted.id)
    if not row:
        raise HTTPException(409, "interaction_inactive")
    instance = services.registry.get(row["provider"])
    if lease and lease.generation == wanted.generation and services.manual_browser:
        await services.manual_browser.close_lease(lease)
    if not instance or not services.interactions.cancel(
        wanted.id, wanted.generation, services.interaction_fingerprint(instance, row["profile"])
    ):
        raise HTTPException(409, "interaction_inactive")
    security.audit("interaction_annulation", "ok", wanted.id[:8], principal=principal)
    return JSONResponse({"status": "cancelled"})
