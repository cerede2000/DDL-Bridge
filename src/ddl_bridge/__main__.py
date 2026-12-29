"""Ligne de commande : ``serve`` (défaut), ``token``, ``keys``, ``check``,
``egress-proxy`` (sortie du navigateur optionnel)."""

from __future__ import annotations

import argparse
import asyncio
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
            }
        )
    return Services(settings, extra)


def _serve(settings: Settings) -> None:
    import uvicorn

    from ddl_bridge.api.app import create_app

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


async def _render_check(settings: Settings, provider: str, url: str, marker: str) -> int:
    """No database, no initialization/healthcheck of plugins, no RDT."""
    import json

    from ddl_bridge import __revision__, __version__
    from ddl_bridge.net.http import DomainLimiter
    from ddl_bridge.providers.registry import ProviderRegistry
    from ddl_bridge.resolve.renderer import FlareSolverrRenderer
    from ddl_bridge.sdk import SDK_VERSION

    backend = None
    limiter = DomainLimiter(settings.domain_concurrency)
    if settings.flaresolverr_enabled and settings.flaresolverr_allowed_hosts:
        backend = FlareSolverrRenderer(
            settings.flaresolverr_url,
            allowed_hosts=settings.flaresolverr_allowed_hosts,
            timeout_ms=settings.flaresolverr_timeout_ms,
            concurrency=settings.flaresolverr_max_concurrency,
            egress_verified=settings.flaresolverr_egress_verified,
        )
    registry = ProviderRegistry(limiter, backend)
    result = {
        "bridge": __version__,
        "revision": __revision__,
        "sdk_version": SDK_VERSION,
        "renderer_configured": backend is not None,
        "public_get_only": True,
    }
    try:
        registry.load(settings.config_dir)
        instance = registry.get(provider)
        if instance is None or instance.provider.context.renderer is None:
            result.update(ok=False, failure="instance_unavailable")
        else:
            renderer = instance.provider.context.renderer
            capability = await renderer.capability(url)
            result.update(allowed=capability.allowed)
            if not capability.allowed:
                result.update(ok=False, failure=str(capability.reason))
            else:
                async with asyncio.timeout(instance.timeout):
                    # No credentials or application client/cookies are passed.
                    from ddl_bridge.net.http import SafeHttp
                    from ddl_bridge.net.safety import HostPolicy

                    client = SafeHttp(
                        HostPolicy(instance.policy.allowed_domains),
                        limiter,
                        timeout=instance.timeout,
                        max_attempts=1,
                    )
                    try:
                        source = await client.get(url, follow_redirects=False)
                        rendered = await renderer.render(source)
                    finally:
                        await client.close()
                changed = marker not in source.text() and marker in rendered.text()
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
                )
    except Exception as exc:
        result.update(ok=False, failure=type(exc).__name__)
    finally:
        # Do not call provider.close() on a plugin that was never initialized.
        for instance in registry.instances.values():
            await instance.http.close()
        if backend is not None:
            await backend.close()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def _csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip().lower() for part in value.split(",") if part.strip())


async def _egress(env) -> None:
    from ddl_bridge.net.egress import EgressProxy
    from ddl_bridge.net.safety import HostPolicy

    allowed = env.get("EGRESS_ALLOWED_HOSTS") or env.get("FLARESOLVERR_ALLOWED_HOSTS", "")
    policy = HostPolicy(_csv(allowed), frozenset(_csv(env.get("EGRESS_PRIVATE_HOSTS", ""))))
    ports = frozenset(int(p) for p in _csv(env.get("EGRESS_PORTS", "80,443")))
    server = await EgressProxy(policy, ports).serve(
        "0.0.0.0",  # noqa: S104 - réseau interne dédié
        int(env.get("EGRESS_PORT", "3128")),
    )
    async with server:
        await server.serve_forever()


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
    commands.add_parser("egress-proxy", help="proxy filtrant du navigateur optionnel")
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

    if args.command == "egress-proxy":
        configure_logging(os.environ.get("LOG_LEVEL", "INFO"))
        asyncio.run(_egress(os.environ))
        return 0

    settings = load_settings()
    configure_logging(settings.log_level)
    if args.command in (None, "serve"):
        _serve(settings)
        return 0
    if args.command == "check":
        return asyncio.run(_check(settings))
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
