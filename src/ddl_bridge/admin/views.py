"""Ce que la console affiche. Aucune valeur inventée, aucun secret, aucun lien."""

from __future__ import annotations

import json
import os
import time
from collections import Counter
from datetime import UTC, datetime

from ddl_bridge import __revision__, __version__
from ddl_bridge.admin.redact import safe_url, safe_value, scrub
from ddl_bridge.config import SECRET_NAMES
from ddl_bridge.search.metrics import latency_summary
from ddl_bridge.services import Services

DELIVERY_STATES = ("pending", "waiting_rdt", "waiting_user", "submitted", "expired", "failed")


MAX_HOSTER_ROWS = 300


def when(value: float | None) -> str | None:
    return datetime.fromtimestamp(value, UTC).isoformat(timespec="seconds") if value else None


def database(services: Services) -> dict:
    path = services.settings.data_dir / "ddl-bridge.sqlite"
    size = sum(
        os.path.getsize(f) for f in (path, path.with_name(path.name + "-wal")) if f.is_file()
    )
    try:
        row = services.db.fetchone("SELECT MAX(version) AS v FROM schema_migrations")
        releases = services.db.count("SELECT COUNT(*) FROM releases")
        schema = row["v"] if row else None
        return {"ok": True, "schema": schema, "releases": releases, "size_bytes": size}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__, "size_bytes": size}


def deliveries_by_state(services: Services) -> dict:
    counts = dict.fromkeys(DELIVERY_STATES, 0)
    for row in services.db.fetchall("SELECT state, COUNT(*) AS n FROM deliveries GROUP BY state"):
        counts[row["state"]] = row["n"]
    return counts


def integrations(services: Services) -> dict:
    settings = services.settings
    return {
        "rdt": {
            "enabled": services.rdt is not None,
            "grab_supported": services.known_download_policy().allowed,
            "url": safe_url(settings.rdt_base_url) if settings.rdt_base_url else "",
        },
        "obsolete_settings": list(services.settings.obsolete_settings),
        "flaresolverr": services.renderer.enabled,
        "tmdb": bool(settings.tmdb_api_key),
        "cinemeta": settings.cinemeta_enabled,
        "wikidata": settings.wikidata_enabled,
        "webhook": bool(settings.notify_webhook_url),
    }


def languages(services: Services) -> dict:
    settings = services.settings
    metadata = services.metadata.status()
    failures = metadata["last_failures"]
    return {
        "search": settings.ddl_search_language,
        "tmdb": settings.tmdb_language or settings.ddl_search_language,
        "tmdb_override": bool(settings.tmdb_language),
        "metadata_sources": metadata["sources"],
        **({"metadata_failures": failures} if failures else {}),
    }


def dashboard(services: Services) -> dict:
    instances = services.registry.instances.values()
    cache = services.engine.cache.statistics()
    return {
        "version": __version__,
        "revision": __revision__,
        "uptime_seconds": int(time.time() - services.started_at),
        "database": database(services),
        "providers": {
            "loaded": len(services.registry.instances),
            "available": sum(
                i.healthy and services.engine.breaker.state(i.id)["state"] != "open"
                for i in instances
            ),
            "load_errors": len(services.registry.errors),
        },
        "search": services.engine.metrics.totals(),
        "cache": cache,
        "integrations": integrations(services),
        "renderer": services.renderer.status(),
        "languages": languages(services),
        "deliveries": deliveries_by_state(services),
        "excluded_candidates": dict(services.excluded),
        "config_reload": services.config_reload,
    }


def _exclusions(services: Services, name: str) -> dict:
    last = services.engine.last_reports.get(name)
    return {
        "last_search": dict(last.rejected) if last else {},
        "since_start": dict(services.engine.metrics.provider(name).rejections),
    }


def provider(services: Services, instance) -> dict:
    last = services.engine.last_reports.get(instance.id)
    metrics = services.engine.metrics.provider(instance.id).snapshot()
    declared = safe_value(instance.declared)
    return {
        "id": instance.id,
        "type": instance.type,
        "plugin_version": instance.manifest.version,
        "capabilities": sorted(instance.manifest.capabilities),
        "healthy": instance.healthy,
        "detail": scrub(instance.detail),
        "last_check": instance.stats.get("check"),
        "last_error": metrics["last_error"],
        "http": {
            "requested": "HTTP/2" if instance.http.allow_http2 else "HTTP/1.1",
            "negotiated": instance.http.last_response,
        },
        "metrics": metrics,
        "latency": latency_summary(services.engine.metrics.provider(instance.id).latencies),
        "configuration": declared,
        "circuit_breaker": services.engine.breaker.state(instance.id),
        "renderer": services.renderer.provider_status(instance.renderer),
        "search_language": instance.search_language,
        "language_origin": instance.language_origin,
        "search_titles": instance.search_titles,
        "feed_circuit_breaker": services.engine.breaker.state(f"{instance.id}:recent"),
        "last_search": last.public() if last else None,
        "exclusions": _exclusions(services, instance.id),
        "resolutions": dict(services.resolver.stats.get(instance.id, {})),
        "debrid_inspection": instance.hub is not None,
    }


def providers(services: Services) -> dict:
    return {
        "providers": [provider(services, i) for i in services.registry.instances.values()],
        "load_errors": {k: scrub(v) for k, v in services.registry.errors.items()},
    }


def delivery(services: Services, item) -> dict:
    return {
        "release": item.release_id,
        "profile": item.profile,
        "title": item.title,
        "state": item.state,
        "detail": item.detail,
        "guid": f"ddlb-{item.release_id}",
        "task_id": item.torrent_id,
        "attempts": item.attempts,
        "post_attempts": item.post_attempts,
        "send_state": item.send_state,
        "attempt_id": item.attempt_id,
        "selected_sources": json.loads(item.selected_sources),
        "deadline_at": when(item.deadline_at),
        "next_attempt_at": when(item.next_attempt_at),
        "post_attempted_at": when(item.post_attempted_at),
    }


def capabilities(services: Services) -> dict:
    """Ce que la découverte sait, sans lien ni identité de compte."""
    policy = services.known_download_policy()
    decided = {
        "allowed": policy.allowed,
        "origin": policy.origin,
        "reason": policy.reason,
        "account_check": policy.account_check,
    }
    service = services.capabilities
    if service is None:
        return {"discovery": "off", "policy": decided}
    found = service.current()
    return {
        "discovery": "auto",
        "policy": decided,
        "debrid": found.provider or "",
        "mode": found.mode,
        "status": found.status,
        "ddl": found.ddl,
        "rdt_version": found.rdt_version,
        "fetched_at": when(found.fetched_at) if found.fetched_at else "",
        "stale": found.stale,
        "last_error": found.error,
        "account_specific": found.account_specific,
        "unassigned_domains": len(found.listing.unassigned),
        "hosters": [
            {
                "name": h.name[:60],
                "status": h.status,
                "domains": len(h.domains),
                "account": h.accessible,
                "quota": h.quota_sufficient,
            }
            for h in found.listing.hosters[:MAX_HOSTER_ROWS]
        ],
    }


def inspection(services: Services) -> dict:
    """Préqualification des fichiers : état du compte et compteurs, aucune adresse."""
    hub = services.inspection
    if hub is None:
        return {"enabled": False}
    return {
        "enabled": True,
        **hub.status(),
        "providers": sorted(i.id for i in services.registry.instances.values() if i.hub),
    }


def rdt(services: Services, limit: int = 100) -> dict:
    deliveries = []
    for item in services.delivery.list(limit):
        entry = delivery(services, item)
        row = services.db.fetchone(
            "SELECT created_at, updated_at FROM deliveries WHERE post_url = ?", (item.post_url,)
        )
        if row:
            entry["created_at"] = when(row["created_at"])
            entry["updated_at"] = when(row["updated_at"])
            entry["duration_seconds"] = int(row["updated_at"] - row["created_at"])
        deliveries.append(entry)
    return {
        **integrations(services)["rdt"],
        "categories": list(services.settings.rdt_categories),
        "supported_hosters": sorted(services.known_download_policy().domains),
        "capabilities": capabilities(services),
        "inspection": inspection(services),
        "by_state": deliveries_by_state(services),
        "deliveries": deliveries,
    }


def stream(services: Services) -> dict:
    """État du parcours Stream : compteurs et motifs, aucune adresse."""
    last = services.last_qualification.get("stremio", {})
    verdicts = last.get("resolution_verdicts", {})
    sources = []
    for instance in services.registry.instances.values():
        counts = verdicts.get(instance.id, {})
        sources.append(
            {
                "id": instance.id,
                "outputs": sorted(instance.manifest.outputs),
                "direct": counts.get("playable_http", 0) + counts.get("playable_hls", 0),
                "hoster": counts.get("hoster_link", 0),
            }
        )
    on_demand = services.stream
    return {
        "alldebrid": {"enabled": True, **on_demand.status()} if on_demand else {"enabled": False},
        "sources": sources,
        "last_search": {
            "status": last.get("status", ""),
            "streams": last.get("streams_returned"),
            "excluded": last.get("excluded_candidates", {}),
        },
        "plays": services.plays.status(),  # demandes de lecture différée
    }


def settings_summary(services: Services) -> dict:
    """Réglages effectifs ; les secrets sont seulement dits présents ou absents."""
    values = services.settings.model_dump(mode="json")
    secret = {name.lower() for name in SECRET_NAMES}
    return {
        key: ("défini" if value else "non défini")
        if key in secret
        # Le nom ne fait masquer qu'un texte, pas une durée ni un interrupteur.
        else safe_value(value, key if isinstance(value, str) else "")
        for key, value in values.items()
    }


def audit_log(services: Services, limit: int = 100) -> list[dict]:
    rows = services.db.fetchall(
        "SELECT at, action, target, outcome, client, via FROM admin_audit ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    return [{**{k: row[k] for k in row.keys()}, "at": when(row["at"])} for row in rows]  # noqa: SIM118


def export(services: Services) -> dict:
    """Instantané de diagnostic à transmettre : ni clé, ni jeton, ni lien."""
    reasons: Counter[str] = Counter(services.excluded)
    return {
        "generated_at": when(time.time()),
        "dashboard": dashboard(services),
        "providers": providers(services),
        "settings": settings_summary(services),
        "excluded_candidates": dict(reasons),
        "deliveries": [
            {k: v for k, v in entry.items() if k != "title"}
            for entry in rdt(services, 50)["deliveries"]
        ],
    }
