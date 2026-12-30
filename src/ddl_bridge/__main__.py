"""Ligne de commande : ``serve`` (défaut), ``token``, ``keys``, ``check``,
``renderer-test``, ``render-check``, ``inspect-check``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import urllib.request

from ddl_bridge.config import Settings, load_settings
from ddl_bridge.demo import DEMO_HOSTER, demo_provider
from ddl_bridge.logging_setup import configure_logging


def build_services(settings: Settings):
    from ddl_bridge.services import Services

    extra = []
    if settings.demo:
        media = os.environ.get("DEMO_MEDIA_URL", "http://media:8080")
        extra.append(demo_provider(settings.data_dir, media))
        settings = settings.model_copy(
            update={
                "rdt_supported_hosters": (*settings.rdt_supported_hosters, DEMO_HOSTER),
                "cinemeta_enabled": False,
                "wikidata_enabled": False,
            }
        )
    return Services(settings, extra)


def _serve(settings: Settings) -> None:
    import uvicorn

    from ddl_bridge.api.app import create_app

    if os.environ.get("MANUAL_BROWSER_ENABLED", "").strip().lower() in ("1", "true", "yes", "on"):
        logging.getLogger("ddl_bridge").warning(
            "MANUAL_BROWSER_ENABLED est ignorée : le navigateur manuel a été retiré en 0.5.0. "
            "Les services manual-browser et manual-egress peuvent être supprimés."
        )
    uvicorn.run(
        create_app(build_services(settings)),
        host=settings.bind_host,
        port=settings.port,
        log_config=None,
        access_log=False,
        server_header=False,
    )


async def _check(settings: Settings) -> int:
    services = build_services(settings)
    failures = 0
    if settings.obsolete_settings:
        names = ", ".join(settings.obsolete_settings)
        print(f"ignoré {names} : le transport vidéo a été retiré (docs/STREAM.md)")
    await services.registry.start()
    for name, message in services.registry.errors.items():
        print(f"ERREUR {name} : {message}")
        failures += 1
    for instance in services.registry.instances.values():
        status = await instance.provider.healthcheck()
        ok = instance.healthy and status.ok
        failures += not ok
        print(f"{'ok    ' if ok else 'ERREUR'} {instance.id} ({instance.type}) {status.detail}")
    await services.close()
    return 1 if failures else 0


async def _renderer_test(settings: Settings, provider: str | None, url: str | None) -> int:
    """Depuis le conteneur : le service de rendu, puis au besoin l'accès d'un
    fournisseur à l'une de ses pages. Ne lit ni n'écrit la base."""
    from ddl_bridge.net.http import DomainLimiter
    from ddl_bridge.providers.registry import ProviderRegistry
    from ddl_bridge.resolve.renderer import renderer_from

    limiter = DomainLimiter()
    service = renderer_from(settings, limiter)
    registry = ProviderRegistry(limiter, service)
    try:
        result = await service.self_test()
        for step in result["steps"]:
            print(f"{'ok   ' if step['ok'] else 'ÉCHEC'} {step['step']:<12} {step['detail']}")
        registry.load(settings.config_dir)
        for name, message in registry.errors.items():
            print(f"ERREUR {name} : {message}")
        for instance in registry.instances.values():
            if instance.allow_render:
                domains = ", ".join(service.domains(instance.policy)) or "aucun domaine"
                print(f"rendu autorisé   {instance.id} : {domains}")
        if not provider:
            return 0 if result["ok"] else 1
        chosen = registry.get(provider)
        if chosen is None or chosen.renderer is None or not url:
            print("fournisseur inconnu ou --url absente", file=sys.stderr)
            return 1
        capability = await chosen.renderer.capability(url)
        if not capability.allowed:
            print(f"ÉCHEC {provider:<12} {capability.reason} : adresse refusée")
            return 1
        rendered = await _direct_then_render(chosen, limiter, url)
        last = service.provider_status(chosen.renderer)["last"] or {}
        detail = last.get("detail") or f"{len(rendered[1].content)} octets reçus"
        name = rendered[1].failure or "ok"
        print(f"{'ok   ' if rendered[1].ok else 'ÉCHEC'} {provider:<12} {name} : {detail}")
        for host in last.get("blocked_hosts", []):
            print(f"       refusé par le filtre : {host}")
        return 0 if result["ok"] and rendered[1].ok else 1
    finally:
        await _close_uninitialized(registry, service)


async def _direct_then_render(instance, limiter, url: str):
    """Le GET anonyme que ferait le fournisseur, puis son rendu. Aucun
    identifiant, aucun cookie, aucune redirection."""
    from ddl_bridge.net.http import SafeHttp
    from ddl_bridge.resolve.renderer import MAX_HTML

    client = SafeHttp(instance.policy, limiter, timeout=instance.timeout, max_attempts=1)
    try:
        source = await client.get(url, follow_redirects=False, max_bytes=MAX_HTML, truncate=True)
        return source, await instance.renderer.render(source)
    finally:
        await client.close()


async def _close_uninitialized(registry, service) -> None:
    """Les plugins chargés pour un diagnostic n'ont pas été initialisés."""
    for instance in registry.instances.values():
        await instance.http.close()
    await service.close()


async def _render_check(settings: Settings, provider: str, url: str, marker: str) -> int:
    """No database, no initialization/healthcheck of plugins, no RDT."""
    import json

    from ddl_bridge import __revision__, __version__
    from ddl_bridge.net.http import DomainLimiter
    from ddl_bridge.providers.registry import ProviderRegistry
    from ddl_bridge.resolve.renderer import renderer_from
    from ddl_bridge.sdk import SDK_VERSION

    limiter = DomainLimiter(settings.domain_concurrency)
    service = renderer_from(settings, limiter)
    registry = ProviderRegistry(limiter, service)
    result = {
        "bridge": __version__,
        "revision": __revision__,
        "sdk_version": SDK_VERSION,
        "renderer_configured": service.enabled,
        "public_get_only": True,
    }
    try:
        registry.load(settings.config_dir)
        instance = registry.get(provider)
        if instance is None or instance.renderer is None:
            result.update(ok=False, failure="instance_unavailable")
        else:
            capability = await instance.renderer.capability(url)
            result.update(allowed=capability.allowed)
            if not capability.allowed:
                result.update(ok=False, failure=str(capability.reason))
            else:
                async with asyncio.timeout(
                    instance.timeout + settings.flaresolverr_timeout_ms / 1000
                ):
                    source, rendered = await _direct_then_render(instance, limiter, url)
                changed = marker not in source.text() and marker in rendered.text()
                last = service.provider_status(instance.renderer)["last"] or {}
                result.update(
                    ok=rendered.ok and changed,
                    source_status=rendered.source_status,
                    status=rendered.status,
                    content_type=rendered.content_type,
                    bytes=len(rendered.content),
                    truncated=rendered.truncated,
                    duration_ms=rendered.duration_ms,
                    marker_added=changed,
                    failure=str(rendered.failure) if rendered.failure else None,
                    detail=last.get("detail", ""),
                    blocked_hosts=last.get("blocked_hosts", []),
                )
    except Exception as exc:
        result.update(ok=False, failure=type(exc).__name__)
    finally:
        await _close_uninitialized(registry, service)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


async def _inspect_check(settings: Settings, args: argparse.Namespace) -> int:
    """Essai à blanc de la préqualification d'une instance : ni base, ni RDT,
    ni déverrouillage ; aucune adresse dans le compte rendu."""
    import json

    from ddl_bridge.integrations.debrid_service import hub_from
    from ddl_bridge.net.http import DomainLimiter
    from ddl_bridge.providers.registry import ProviderRegistry
    from ddl_bridge.resolve.renderer import renderer_from
    from ddl_bridge.sdk import DebridSource, MediaType, SearchOutcome, SearchQuery

    limiter = DomainLimiter(settings.domain_concurrency)
    service = renderer_from(settings, limiter)
    hub = hub_from(settings, lambda: settings.rdt_supported_hosters)
    registry = ProviderRegistry(limiter, service, hub=hub)
    result: dict = {"provider": args.provider, "releases": []}
    try:
        registry.load(settings.config_dir)
        instance = registry.get(args.provider)
        if instance is None:
            result.update(ok=False, failure="instance_indisponible")
        elif instance.inspection is None or hub is None:
            result.update(
                ok=False,
                failure="prequalification_non_autorisee",
                enabled=settings.debrid_inspection_enabled,
            )
        else:
            await asyncio.wait_for(instance.provider.initialize(), instance.timeout)
            media_type = MediaType.SERIES if args.season is not None else MediaType.MOVIE
            query = SearchQuery(
                text=args.query,
                media_type=media_type,
                season=args.season,
                episode=args.episode,
            )
            async with instance.inspecting("search", instance.timeout * 0.9) as session:
                found = await instance.provider.search(query)
                if isinstance(found, SearchOutcome):
                    found = found.releases
                for release in found[: args.limit]:
                    links = await instance.provider.get_links(release)
                    states: dict[str, int] = {}
                    files: list[int | None] = []
                    for link in links:
                        source = DebridSource(
                            release_ref=release.ref[:512],
                            origin_ref=str(len(files) + sum(states.values())),
                            kind=link.kind,
                            url=link.url,
                        )
                        assert session is not None  # instance autorisée
                        seen = await session.inspect(source, intent="search")
                        states[seen.state] = states.get(seen.state, 0) + 1
                        files += [f.size for f in seen.files]
                    result["releases"].append(
                        {
                            "name": release.name,
                            "links": len(links),
                            "states": states,
                            "file_sizes": files,
                        }
                    )
            status = hub.status()
            result.update(ok=True, account=status["state"], calls=status["calls"])
    except Exception as exc:  # jamais le texte : il peut contenir une adresse
        result.update(ok=False, failure=type(exc).__name__)
    finally:
        if hub is not None:
            await hub.close()
            await hub.account.close()
        await _close_uninitialized(registry, service)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ddl-bridge")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="démarre le service")
    commands.add_parser("keys", help="affiche les clés (à ne pas copier dans un journal)")
    commands.add_parser("check", help="vérifie la configuration des fournisseurs")
    commands.add_parser("healthcheck", help="interroge /healthz en local")
    render_check = commands.add_parser("render-check", help="recette GET JS publique, sans RDT")
    render_check.add_argument("--provider", required=True)
    render_check.add_argument("--url", required=True)
    render_check.add_argument("--marker", required=True)
    inspect = commands.add_parser(
        "inspect-check", help="préqualification à blanc d'une instance, sans RDT"
    )
    inspect.add_argument("--provider", required=True)
    inspect.add_argument("--query", required=True, help="titre cherché")
    inspect.add_argument("--season", type=int)
    inspect.add_argument("--episode", type=int)
    inspect.add_argument("--limit", type=int, default=5, help="releases examinées")
    renderer = commands.add_parser("renderer-test", help="essaie le service de rendu JavaScript")
    renderer.add_argument("--provider", help="essayer l'accès de ce fournisseur")
    renderer.add_argument("--url", help="une page d'un domaine de ce fournisseur")
    token = commands.add_parser("token", help="gère les jetons Stremio")
    token.add_argument("action", choices=("list", "add", "revoke"))
    token.add_argument("value", nargs="?", help="profil (add) ou identifiant (revoke)")
    token.add_argument("--label", default="")
    args = parser.parse_args(argv)

    if args.command == "healthcheck":
        port = int(os.environ.get("PORT", "8787"))
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as reply:
                return 0 if reply.status == 200 else 1
        except OSError:
            return 1

    settings = load_settings()
    configure_logging(settings.log_level)
    if args.command in (None, "serve"):
        _serve(settings)
        return 0
    if args.command == "check":
        return asyncio.run(_check(settings))
    if args.command == "renderer-test":
        return asyncio.run(_renderer_test(settings, args.provider, args.url))
    if args.command == "inspect-check":
        return asyncio.run(_inspect_check(settings, args))
    if args.command == "render-check":
        return asyncio.run(_render_check(settings, args.provider, args.url, args.marker))

    services = build_services(settings)
    if args.command == "keys":
        print(f"Clé Newznab (Prowlarr) : {services.newznab_key}")
        print(f"Clé de diagnostic      : {services.admin_key}")
        stored = settings.data_dir / "secrets" / "stremio_token"
        initial = settings.stremio_token or (stored.read_text().strip() if stored.exists() else "")
        if services.tokens.profile_for(initial):
            print(f"Manifeste Stremio      : {settings.public_url}/{initial}/manifest.json")
    elif args.action == "list":
        for row in services.tokens.list():
            state = "révoqué" if row["revoked"] else "actif"
            print(f"{row['id']}  {row['profile']:<12} {state:<8} {row['label']}")
    elif args.action == "add":
        profile = args.value or "default"
        if profile != "default" and profile not in services.profiles:
            print(f"profil inconnu : {profile}", file=sys.stderr)
            return 1
        value = services.tokens.create(profile, args.label)
        print(f"{settings.public_url}/{value}/manifest.json")
    else:
        count = services.tokens.revoke(args.value or "")
        print(f"{count} jeton(s) révoqué(s)")
        return 0 if count else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
