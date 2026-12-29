"""Ligne de commande : ``serve`` (défaut), ``token``, ``keys``, ``check``,
``renderer-test``, ``egress-proxy`` (sortie du navigateur optionnel)."""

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
        await registry.start()
        page = await chosen.renderer.render(url)
        detail = page.detail or f"{len(page.html)} caractères reçus"
        print(f"{'ok   ' if page.ok else 'ÉCHEC'} {provider:<12} {page.status} : {detail}")
        return 0 if result["ok"] and page.ok else 1
    finally:
        await registry.close()
        await service.close()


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
    commands.add_parser("egress-proxy", help="proxy filtrant du navigateur optionnel")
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
    if args.command == "renderer-test":
        return asyncio.run(_renderer_test(settings, args.provider, args.url))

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
