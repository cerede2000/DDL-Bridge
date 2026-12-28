"""Assemblage du service : un seul moteur partagé par les deux sorties."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import Counter

from ddl_bridge.config import Settings
from ddl_bridge.db.database import Database
from ddl_bridge.integrations.mediaflow import MediaFlow
from ddl_bridge.integrations.rdt import DeliveryService, RdtClient
from ddl_bridge.metadata.resolver import MetadataResolver
from ddl_bridge.net.http import DomainLimiter, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.profiles import Profile, load_profiles
from ddl_bridge.providers.registry import ProviderRegistry
from ddl_bridge.resolve.hosts import host_key
from ddl_bridge.resolve.pipeline import SUBSTITUTED, Qualification, Resolver
from ddl_bridge.resolve.renderer import FlareSolverrRenderer
from ddl_bridge.sdk import ResolutionState
from ddl_bridge.search.engine import SearchEngine, Stored, group_releases
from ddl_bridge.security import Signer, TokenStore, ensure_secret

log = logging.getLogger("ddl_bridge")


def one_package_per_hoster(result: Qualification) -> list[str]:
    """RDT télécharge tous les liens de l'hébergeur retenu : un seul
    conditionnement par hébergeur, les autres hébergeurs servant de miroirs.
    """
    links: list[str] = []
    used: set[str] = set()
    for package in result.packages:
        urls = [r.url for r in package.resolutions if r.url]
        hosts = {host_key(url) for url in urls}
        if hosts & used:
            continue
        used |= hosts
        links += urls
    return list(dict.fromkeys(links))


def _resolution_settings(settings: Settings) -> str:
    """Réglages globaux qui peuvent changer un verdict de résolution."""
    renderer = (
        settings.flaresolverr_enabled,
        settings.flaresolverr_url,
        settings.flaresolverr_allowed_hosts,
    )
    mediaflow = (settings.mediaflow_url, settings.mediaflow_api_password)
    raw = json.dumps([settings.rdt_supported_hosters, renderer, mediaflow])
    return hashlib.sha256(raw.encode()).hexdigest()


class Services:
    def __init__(self, settings: Settings, extra_providers: list[dict] | None = None) -> None:
        self.settings = settings
        data = settings.data_dir
        self.db = Database(data / "ddl-bridge.sqlite")
        self.newznab_key = ensure_secret(data, "newznab_api_key", settings.newznab_api_key)
        self.admin_key = ensure_secret(data, "admin_api_key", settings.admin_api_key)
        self.signer = Signer(ensure_secret(data, "signing_key", settings.signing_key))
        self.tokens = TokenStore(self.db)
        self.tokens.set_initial(
            ensure_secret(data, "stremio_token", settings.stremio_token), "default"
        )
        self.profiles = load_profiles(settings.config_dir)
        self.limiter = DomainLimiter(settings.domain_concurrency)
        self.registry = ProviderRegistry(self.limiter)
        self.registry.load(settings.config_dir, extra_providers)
        self.engine = SearchEngine(
            self.db,
            self.registry,
            budget=settings.search_budget_seconds,
            ttl_positive=settings.cache_ttl_positive,
            ttl_negative=settings.cache_ttl_negative,
            ttl_partial=settings.cache_ttl_partial,
            rss_refresh=settings.rss_refresh_seconds,
        )
        self.renderer = None
        if settings.flaresolverr_enabled and settings.flaresolverr_allowed_hosts:
            self.renderer = FlareSolverrRenderer(
                settings.flaresolverr_url,
                allowed_hosts=settings.flaresolverr_allowed_hosts,
                timeout_ms=settings.flaresolverr_timeout_ms,
                concurrency=settings.flaresolverr_max_concurrency,
            )
        self.resolver = Resolver(
            self.db,
            self.registry,
            self.limiter,
            settings.rdt_supported_hosters,
            self.renderer,
            ttl=settings.cache_ttl_positive,
            settings_key=_resolution_settings(settings),
            titles=self.known_titles,
        )
        self.metadata = MetadataResolver(
            self.db,
            self.limiter,
            tmdb_url=settings.tmdb_url,
            tmdb_api_key=settings.tmdb_api_key,
            cinemeta_url=settings.cinemeta_url if settings.cinemeta_enabled else "",
        )
        self.mediaflow = None
        if settings.mediaflow_url and settings.mediaflow_api_password:
            self.mediaflow = MediaFlow(settings.mediaflow_url, settings.mediaflow_api_password)

        self.rdt = None
        if settings.rdt_link_delivery_enabled and settings.grab_supported:
            if not settings.rdt_base_url:
                raise ValueError("RDT_BASE_URL requis quand la remise est activée")
            self.rdt = RdtClient(
                settings.rdt_base_url,
                settings.rdt_username,
                settings.rdt_password,
                timeout=settings.rdt_timeout,
            )
        self._webhook = None
        if settings.notify_webhook_url:
            from urllib.parse import urlsplit

            host = urlsplit(settings.notify_webhook_url).hostname or ""
            self._webhook = SafeHttp(HostPolicy((host,), frozenset({host})), self.limiter)
        self.delivery = DeliveryService(
            self.db,
            self.rdt,
            self.links_for,
            categories=settings.rdt_categories,
            deadline=settings.rdt_delivery_deadline_seconds,
            poll=settings.rdt_poll_seconds,
            notify=self.notify if self._webhook else None,
            refusal=self.refusal,
            # Un envoi sans réponse peut encore aboutir chez RDT.
            uncertain_hold=max(30.0, 3 * settings.rdt_timeout),
        )
        self.excluded: Counter[str] = Counter()
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self.started_at = time.time()

    async def known_titles(self, item: Stored) -> tuple[str, ...]:
        """Titres original et traduits de l'œuvre, si son identifiant est connu."""
        release = item.release
        if not (release.imdb_id or release.tmdb_id):
            return ()
        media = await self.metadata.resolve(release.type, release.imdb_id, release.tmdb_id)
        return media.all_titles()

    @property
    def arr_profile(self) -> Profile:
        return self.profiles.get("arr") or self.profiles["default"]

    def profile_for_token(self, token: str) -> Profile | None:
        name = self.tokens.profile_for(token)
        if name is None:
            return None
        return self.profiles.get(name) or (self.profiles["default"] if name == "default" else None)

    def siblings(self, item: Stored, profile: Profile) -> list[Stored]:
        """La release et ses éditions identiques chez d'autres fournisseurs ;
        vide si le profil ou ses fournisseurs ne l'admettent plus.
        """
        if not self.engine.admits(profile, item):
            return []
        rows = self.db.fetchall(
            "SELECT id FROM releases WHERE media_type = ? AND norm_title = "
            "(SELECT norm_title FROM releases WHERE id = ?) AND season IS ? LIMIT 200",
            (item.release.type, item.id, item.release.season),
        )
        stored = [
            s
            for row in rows
            if (s := self.engine.load(row["id"])) and self.engine.admits(profile, s)
        ]
        stored.sort(key=lambda s: s.id != item.id)  # la release demandée reste principale
        for group in group_releases(stored):
            if group.primary.id == item.id:
                return group.members
        return [item]

    async def links_for(self, release_id: str, profile_id: str) -> tuple[list[str], str]:
        """Liens d'hébergeur revérifiés au moment de la remise."""
        item = self.engine.load(release_id)
        if item is None:
            return [], "release_inconnue"
        # Jamais de repli : d'autres filtres que ceux choisis ne s'appliquent pas.
        profile = self.profiles.get(profile_id)
        if profile is None:
            return [], "profil_supprime"
        if item.superseded:
            return [], SUBSTITUTED
        if not self.engine.admits(profile, item):
            return [], "hors_profil"
        result = await self.resolver.qualify(
            self.siblings(item, profile), frozenset({ResolutionState.HOSTER_LINK}), fresh=True
        )
        if refused := self.refusal(release_id, profile_id):  # apparu pendant la vérification
            return [], refused
        links = one_package_per_hoster(result)
        if links:
            return links, ""
        reason = result.excluded.most_common(1)
        return [], reason[0][0] if reason else "aucun_lien"

    def refusal(self, release_id: str, profile_id: str) -> str:
        """Ce qui interdit à cet instant de remettre quoi que ce soit, sinon ""."""
        item = self.engine.load(release_id)
        if item is None:
            return "release_inconnue"
        profile = self.profiles.get(profile_id)
        if profile is None:
            return "profil_supprime"
        if item.superseded:
            return SUBSTITUTED
        return "" if self.engine.admits(profile, item) else "hors_profil"

    async def notify(self, title: str) -> None:
        """Notification privée unique, sans URL ni lien."""
        response = await self._webhook.post(  # type: ignore[union-attr]
            self.settings.notify_webhook_url,
            json_body={
                "content": f"Intervention requise dans RDT Client (Waiting for links) : {title}"
            },
            follow_redirects=False,
        )
        if response.status >= 300:
            log.warning("webhook : HTTP %d", response.status)

    async def start(self) -> None:
        await self.registry.start()
        if self.rdt is not None:
            self._tasks.append(asyncio.create_task(self.delivery.run_forever(self._stop)))
        self._tasks.append(asyncio.create_task(self._housekeeping()))

    async def _housekeeping(self) -> None:
        while not self._stop.is_set():
            self.db.purge_expired()
            try:
                await asyncio.wait_for(self._stop.wait(), 600)
            except TimeoutError:
                pass

    async def close(self) -> None:
        self._stop.set()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.registry.close()
        await self.resolver.close()
        await self.metadata.close()
        for client in (self.renderer, self.mediaflow, self.rdt, self._webhook):
            if client is not None:
                await client.close()
        self.db.close()
