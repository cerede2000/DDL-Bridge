"""Assemblage du service : un seul moteur partagé par les deux sorties."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import Counter
from dataclasses import replace
from urllib.parse import urlsplit

from ddl_bridge import __version__
from ddl_bridge.config import Settings
from ddl_bridge.config_reload import ConfigGate, Snapshot, snapshot
from ddl_bridge.db.database import Database
from ddl_bridge.integrations.alldebrid import AllDebridClient
from ddl_bridge.integrations.capabilities import (
    Capabilities,
    CapabilityService,
    DownloadPolicy,
    download_policy,
)
from ddl_bridge.integrations.debrid_account import DebridAccount, Pacer
from ddl_bridge.integrations.debrid_delivery import DebridDelivery
from ddl_bridge.integrations.debrid_hosts import OFFICIAL_APIS, PublicHosterLists
from ddl_bridge.integrations.debrid_service import hub_from, profile_allows, request_profile
from ddl_bridge.integrations.interactions import Interactions
from ddl_bridge.integrations.rdt import DeliveryService, RdtClient, SelectedLinks
from ddl_bridge.metadata.resolver import MetadataResolver
from ddl_bridge.net.http import DomainLimiter, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.profiles import Profile, parse_profiles
from ddl_bridge.providers.registry import Instance, ProviderRegistry
from ddl_bridge.resolve.hosts import HosterDirectory
from ddl_bridge.resolve.pipeline import SUBSTITUTED, Accept, Qualification, Resolver
from ddl_bridge.resolve.renderer import renderer_from
from ddl_bridge.resolve.stream_offer import PlayLog
from ddl_bridge.sdk import (
    InteractionResume,
    InteractionSignal,
    Resolution,
    ResolutionState,
    SearchQuery,
)
from ddl_bridge.search.engine import SearchEngine, SearchResult, Stored, group_releases
from ddl_bridge.search.health import CircuitBreaker
from ddl_bridge.search.provider_cache import provider_key
from ddl_bridge.security import Signer, TokenStore, ensure_secret

log = logging.getLogger("ddl_bridge")


def one_package_per_hoster(
    result: Qualification, directory: HosterDirectory | None = None
) -> list[str]:
    """RDT télécharge tous les liens de l'hébergeur retenu : un seul
    conditionnement par hébergeur, les autres hébergeurs servant de miroirs.
    """
    directory = directory or HosterDirectory()
    links = SelectedLinks()
    used: set[str] = set()
    for package in result.packages:
        urls = [r.url for r in package.resolutions if r.url]
        # Un lien virtuel compte pour son hébergeur réel autant que pour
        # l'adresse que RDT regroupera.
        real = [f"https://{r.host}/" for r in package.resolutions if r.host]
        hosts = set().union(*(directory.keys(url) for url in urls + real))
        if hosts & used:
            continue
        used |= hosts
        links.extend(url for url in urls if url not in links)
        links.resolutions += [r for r in package.resolutions if r.url]
        if urls:
            links.sources[package.member.id] = package.member.release.provider
    return links


ACCOUNT_DIFFERS = "rdt:account_differs"


def accept_download(policy: DownloadPolicy) -> Accept | None:
    """Un lien que le débrideur de RDT ne prend pas en charge ne compte pas.
    Sans politique utilisable, rien n'est écarté : une panne ne fait pas un
    résultat vide, c'est la remise qui est refusée."""
    if not policy.allowed:
        return None

    def accept(resolution: Resolution) -> tuple[str, bool]:
        if resolution.state != ResolutionState.HOSTER_LINK or not resolution.url:
            return "", False
        if resolution.via:
            # Un lien virtuel n'est lisible que par le débrideur qui l'a émis.
            if not policy.provider:  # débrideur de RDT non établi : rien supposé
                return "debrideur_inconnu", True
            if policy.provider != resolution.via:
                return "debrideur_incompatible", False
            if policy.account_check == "different":
                return "compte_debrideur_different", False
            if policy.account_check not in ("same", "declared"):  # jamais présumé
                return "compte_debrideur_non_verifie", True
            return policy.verdict(f"https://{resolution.host}/")
        return policy.verdict(resolution.url)

    return accept


def _resolution_settings(settings: Settings) -> str:
    """Réglages globaux qui peuvent changer un verdict de résolution."""
    renderer = (settings.solver_enabled, settings.solver_url)
    raw = json.dumps([settings.rdt_supported_hosters, renderer])
    return hashlib.sha256(raw.encode()).hexdigest()


class Services:
    def __init__(self, settings: Settings, extra_providers: list[dict] | None = None) -> None:
        self.settings = settings
        data = settings.data_dir
        self.db = Database(data / "ddl-bridge.sqlite")
        self.interactions = Interactions(self.db)
        self.newznab_key = ensure_secret(data, "newznab_api_key", settings.newznab_api_key)
        self.admin_key = ensure_secret(data, "admin_api_key", settings.admin_api_key)
        if len(self.admin_key) < 16:
            log.warning("ADMIN_API_KEY est courte : la laisser vide pour une clé générée")
        self.signer = Signer(ensure_secret(data, "signing_key", settings.signing_key))
        self.tokens = TokenStore(self.db)
        self.tokens.set_initial(
            ensure_secret(data, "stremio_token", settings.stremio_token), "default"
        )
        self.configuration = ConfigGate()
        self._extra_providers = list(extra_providers or [])
        self._config_snapshot = snapshot(settings.config_dir, settings.profiles_dir)
        self._reload_lock = asyncio.Lock()
        self.config_reload: dict[str, object] = {
            "generation": 1,
            "last_success_at": None,
            "last_error": "",
        }
        self.profiles = parse_profiles(self._config_snapshot[0])
        self.limiter = DomainLimiter(settings.domain_concurrency)
        self.renderer = renderer_from(settings, self.limiter)
        if settings.legacy_solver_enabled:
            log.warning(
                "FLARESOLVERR_ENABLED est obsolète : définir SOLVER_ENABLED (service turnsolver)"
            )
        if settings.legacy_solver_settings:
            log.warning(
                "réglages ignorés, FlareSolverr est remplacé par turnsolver : %s",
                ", ".join(settings.legacy_solver_settings),
            )
        if settings.obsolete_settings:
            log.warning(
                "réglages ignorés, le bridge ne transporte plus aucun média : %s",
                ", ".join(settings.obsolete_settings),
            )
        # Comptes AllDebrid : avec la même clé, préqualification et Stream
        # partagent le même, donc ses limites. Avec deux clés, la cadence reste
        # commune : le service compte aussi les appels par adresse.
        pacer = Pacer()
        stream_account = None
        if settings.stream_alldebrid_enabled:
            key = settings.stream_alldebrid_api_key
            stream_account = DebridAccount(
                AllDebridClient(settings.alldebrid_api_url, key), key=key, pacer=pacer
            )
        inspection_key = settings.debrid_inspection_alldebrid_api_key
        shared = (
            stream_account
            if inspection_key and inspection_key == settings.stream_alldebrid_api_key
            else None
        )
        self.inspection = hub_from(
            settings, lambda: self.resolver.hosters, account=shared, pacer=pacer
        )
        accounts = (stream_account, self.inspection.account if self.inspection else None)
        self.debrid_accounts = tuple(dict.fromkeys(a for a in accounts if a is not None))
        if self.inspection is not None and not self.inspection.configured:
            log.warning("préqualification activée sans clé : aucune page ne sera lue")
        self.registry = ProviderRegistry(
            self.limiter, self.renderer, settings.ddl_search_language, self.inspection
        )
        self.registry.load(
            settings.config_dir, self._extra_providers, content=self._config_snapshot[1]
        )
        self.engine = SearchEngine(
            self.db,
            self.registry,
            budget=settings.search_budget_seconds,
            ttl_positive=settings.cache_ttl_positive,
            ttl_negative=settings.cache_ttl_negative,
            ttl_partial=settings.cache_ttl_partial,
            ttl_error=settings.cache_ttl_error,
            rss_refresh=settings.rss_refresh_seconds,
            max_entries=settings.cache_max_entries,
            breaker=CircuitBreaker(
                threshold=settings.circuit_failure_threshold,
                cooldown=settings.circuit_cooldown_seconds,
                max_cooldown=settings.circuit_max_cooldown_seconds,
            ),
        )
        with self.db.transaction():
            self._record_sources(self.registry.instances)
        self.resolver = Resolver(
            self.db,
            self.registry,
            self.limiter,
            settings.rdt_supported_hosters,
            ttl=settings.cache_ttl_resolution,
            settings_key=_resolution_settings(settings),
            titles=self.known_titles,
        )
        self.metadata = MetadataResolver(
            self.db,
            self.limiter,
            tmdb_url=settings.tmdb_url,
            tmdb_api_key=settings.tmdb_api_key,
            cinemeta_url=settings.cinemeta_url if settings.cinemeta_enabled else "",
            wikidata_url=settings.wikidata_url if settings.wikidata_enabled else "",
            wikidata_user_agent=settings.wikidata_user_agent or f"ddl-bridge/{__version__}",
            budget=settings.metadata_budget_seconds,
            ttl=settings.cache_ttl_metadata,
            language=settings.tmdb_language or settings.ddl_search_language,
        )
        self.rdt = None
        discovery = settings.rdt_discovery == "auto"
        if settings.rdt_link_delivery_enabled and (discovery or settings.grab_supported):
            if not settings.rdt_base_url:
                raise ValueError("RDT_BASE_URL requis quand la remise est activée")
            self.rdt = RdtClient(
                settings.rdt_base_url,
                settings.rdt_username,
                settings.rdt_password,
                timeout=settings.rdt_timeout,
            )
        self.capabilities = None
        if self.rdt is not None and discovery:
            apis = {
                "alldebrid": settings.alldebrid_api_url,
                "realdebrid": settings.realdebrid_api_url,
                "torbox": settings.torbox_api_url,
                "debridlink": settings.debridlink_api_url,
            }
            self.capabilities = CapabilityService(
                self.rdt,
                PublicHosterLists(apis, timeout=settings.rdt_timeout),
                ttl=settings.rdt_discovery_seconds,
                on_change=self._capabilities_changed,
                # En mode natif, le compte ne se lit que s'il sert à une remise.
                # Même déclaré identique : une différence observée l'emporte.
                read_account=self.inspection is not None,
            )
        self.stream = None
        if stream_account is not None:
            host = urlsplit(settings.alldebrid_api_url).hostname or ""
            replaced = settings.alldebrid_api_url != OFFICIAL_APIS["alldebrid"]
            self.stream = DebridDelivery(
                stream_account,
                PublicHosterLists({"alldebrid": settings.alldebrid_api_url}),
                private_hosts=frozenset({host}) if replaced else frozenset(),
                on_change=self._update_hosters,
            )
        self.plays = PlayLog()
        self._webhook = None
        if settings.notify_webhook_url:
            host = urlsplit(settings.notify_webhook_url).hostname or ""
            self._webhook = SafeHttp(HostPolicy((host,), frozenset({host})), self.limiter)
        self._adopt_interaction_fingerprints()
        self.delivery = DeliveryService(
            self.db,
            self.rdt,
            self.links_for,
            categories=settings.rdt_categories,
            deadline=settings.rdt_delivery_deadline_seconds,
            poll=settings.rdt_poll_seconds,
            notify=self.notify if self._webhook else None,
            refusal=self.refusal,
            recheck=self.handoff_refusal,
            config_lease=self.configuration.read,
            # Un envoi sans réponse peut encore aboutir chez RDT.
            uncertain_hold=max(30.0, 3 * settings.rdt_timeout),
        )
        row = self.db.fetchone("SELECT value FROM kv WHERE key = ?", (ACCOUNT_DIFFERS,))
        self._accounts_differ = row is not None and row["value"] == self._difference_scope()
        self.excluded: Counter[str] = Counter()
        self.last_qualification: dict[str, dict] = {}
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self.started_at = time.time()

    def _capabilities_changed(self, caps: Capabilities) -> None:
        self._update_hosters()

    def _update_hosters(self) -> None:
        """Les domaines annoncés par les débrideurs complètent ceux des réglages
        pour reconnaître un lien d'hébergeur ; ce que chaque sortie accepte reste
        décidé par sa propre politique."""
        found = list(self.settings.rdt_supported_hosters)
        if self.capabilities is not None:
            found += self.capabilities.current().domains
        if self.stream is not None:
            found += self.stream.domains
        self.resolver.set_hosters(tuple(dict.fromkeys(found)))

    async def download_policy(self) -> DownloadPolicy:
        caps = await self.capabilities.ensure() if self.capabilities else None
        policy = download_policy(caps, self.settings)
        mine = ""
        if policy.allowed and self.inspection is not None and policy.provider == "alldebrid":
            mine = await self.inspection.account.identity()
        return self._account_checked(policy, caps, mine)

    def known_download_policy(self) -> DownloadPolicy:
        """Sans appel : pour les pages d'état et le diagnostic."""
        caps = self.capabilities.current() if self.capabilities else None
        mine = self.inspection.account.known_identity() if self.inspection else ""
        return self._account_checked(download_policy(caps, self.settings), caps, mine)

    def _account_checked(
        self, policy: DownloadPolicy, caps: Capabilities | None, mine: str
    ) -> DownloadPolicy:
        """Le compte de préqualification est-il celui de RDT ? D'après ce que
        chacun annonce ; à défaut, sur déclaration de l'administrateur, qui ne
        prévaut jamais sur une différence observée."""
        # La préqualification est AllDebrid : le nom annoncé par RDT pour un autre
        # débrideur ne se compare pas.
        theirs = caps.account if caps and caps.provider == "alldebrid" else ""
        if caps is None:  # découverte coupée : plus rien ne pourrait l'infirmer
            self._remember_difference(False)
        if mine and theirs:
            self._remember_difference(mine != theirs)
            check = "different" if mine != theirs else "same"
        elif self._accounts_differ:  # observée, et rien depuis ne l'infirme
            check = "different"
        elif self.settings.debrid_inspection_same_account_as_rdt:
            check = "declared"
        elif (caps is not None and caps.account_stale) or (
            self.inspection is not None and self.inspection.account.identity_expired()
        ):
            check = "expired"
        else:
            check = "unknown"
        return replace(policy, account_check=check)

    def _confirmed(self, provider: str) -> None:
        """Une personne a fait la vérification : la page peut être rendue de nouveau."""
        if self.renderer is not None:
            self.renderer.confirmed(provider)

    def handoff_refusal(self, links: list[str]) -> str:
        """Juste avant l'envoi, sans appel : la politique du moment accepte-t-elle
        toujours ce qui a été vérifié ?"""
        if not isinstance(links, SelectedLinks):
            return ""
        policy = self.known_download_policy()
        if not policy.allowed:
            return policy.reason
        accept = accept_download(policy)
        for resolution in links.resolutions:
            if accept and (reason := accept(resolution)[0]):
                return reason
        return ""

    def _difference_scope(self) -> str:
        """Une différence observée vaut pour cette clé et cette instance de RDT."""
        generation = self.inspection.generation if self.inspection else ""
        raw = f"{generation}|{self.settings.rdt_base_url}"
        return hashlib.sha256(raw.encode()).hexdigest()

    def _remember_difference(self, differ: bool) -> None:
        if differ == self._accounts_differ:
            return
        self._accounts_differ = differ
        if differ:  # retenue après un redémarrage : ni nom ni empreinte de compte
            self.db.execute(
                "INSERT OR REPLACE INTO kv (key, value, expires_at) VALUES (?, ?, NULL)",
                (ACCOUNT_DIFFERS, self._difference_scope()),
            )
        else:
            self.db.execute("DELETE FROM kv WHERE key = ?", (ACCOUNT_DIFFERS,))

    def hoster_directory(self) -> HosterDirectory:
        if self.capabilities is None:
            return HosterDirectory()
        listing = self.capabilities.current().listing
        return HosterDirectory((h.name, h.domains) for h in listing.hosters)

    async def known_titles(self, item: Stored) -> tuple[str, ...]:
        """Titres original et traduits de l'œuvre, si son identifiant est connu."""
        release = item.release
        if not (release.imdb_id or release.tmdb_id):
            return ()
        media = await self.metadata.resolve(release.type, release.imdb_id, release.tmdb_id)
        languages = {i.search_language for i in self.registry.instances.values()}
        localized = [media.localized_title(tag) for tag in sorted(languages)]
        return tuple(dict.fromkeys([*media.all_titles(), *(t for t in localized if t)]))

    @property
    def arr_profile(self) -> Profile:
        return self.profiles.get("arr") or self.profiles["default"]

    def profile_for_token(self, token: str) -> Profile | None:
        name = self.tokens.profile_for(token)
        if name is None:
            return None
        return self.profiles.get(name) or (self.profiles["default"] if name == "default" else None)

    def interaction_fingerprint(self, instance: Instance, profile_id: str) -> str:
        profile = self.profiles.get(profile_id)
        rules = self.engine.fingerprint(profile) if profile else ""
        return hashlib.sha256(
            (
                self.interactions.fingerprint(instance)
                + rules
                + str(instance.declared.get("interaction_url") or "")
            ).encode()
        ).hexdigest()

    def _adopt_interaction_fingerprints(self) -> None:
        """``interaction_browser_hosts`` n'a plus d'effet et ne fait plus partie
        de l'empreinte : les demandes en attente d'une instance qui le déclare
        encore gardent leur validité."""
        for instance in self.registry.instances.values():
            hosts = instance.declared.get("interaction_browser_hosts")
            if not hosts:
                continue
            for profile_id in self.profiles:
                current = self.interaction_fingerprint(instance, profile_id)
                profile = self.profiles[profile_id]
                former = hashlib.sha256(
                    (
                        self.interactions.fingerprint(instance)
                        + self.engine.fingerprint(profile)
                        + str(instance.declared.get("interaction_url") or "")
                        + json.dumps(hosts)
                    ).encode()
                ).hexdigest()
                self.db.execute(
                    "UPDATE interactions SET fingerprint = ? "
                    "WHERE provider = ? AND profile = ? AND fingerprint = ?",
                    (current, instance.id, profile_id, former),
                )

    def record_search_interactions(
        self, profile: Profile, query: SearchQuery, result: SearchResult
    ) -> None:
        for report in result.reports:
            instance = self.registry.get(report.provider)
            if instance and report.ok and report.kept and not report.cached:
                self.interactions.close_before(
                    "search",
                    provider_key(instance, query, instance.secrets()),
                    profile.id,
                    instance.id,
                    self.interaction_fingerprint(instance, profile.id),
                )
            if instance and report.interaction:
                self.interactions.record_before(
                    kind="search",
                    member=provider_key(instance, query, instance.secrets()),
                    profile=profile.id,
                    provider=instance.id,
                    fingerprint=self.interaction_fingerprint(instance, profile.id),
                    account_scope=self.interactions.fingerprint(instance),
                    signal=InteractionSignal.model_validate(report.interaction),
                    title=(query.media.title if query.media else query.text) or "Recherche",
                    payload=query.model_dump_json(),
                )

    def record_qualification_interaction(
        self, profile: Profile, member: Stored, signal: InteractionSignal
    ) -> None:
        instance = self.registry.get(member.release.provider)
        if instance and self.engine.admits(profile, member):
            self.interactions.record_before(
                kind="qualification",
                member=member.id,
                profile=profile.id,
                provider=instance.id,
                fingerprint=self.interaction_fingerprint(instance, profile.id),
                account_scope=self.interactions.fingerprint(instance),
                signal=signal,
                title=member.release.name,
            )

    def close_qualification_interaction(self, profile: Profile, member: Stored) -> None:
        instance = self.registry.get(member.release.provider)
        if instance:
            self.interactions.close_before(
                "qualification",
                member.id,
                profile.id,
                instance.id,
                self.interaction_fingerprint(instance, profile.id),
            )

    def interaction_current(self, row: dict) -> bool:
        instance = self.registry.get(row["provider"])
        profile = self.profiles.get(row["profile"])
        if not instance or not profile:
            return False
        if not self.interactions.matches(
            row["id"], self.interaction_fingerprint(instance, profile.id)
        ):
            return False
        if row["kind"] == "delivery":
            return not (
                self.refusal(row["release_id"], profile.id)
                or self.refusal(row["member_id"], profile.id)
            )
        if row["kind"] == "qualification":
            return not self.refusal(row["member_id"], profile.id)
        return bool(
            instance.healthy
            and instance.id in {inst.id for inst in self.engine.instances_for(profile, None)}
        )

    async def retry_before(self, ident: str) -> None:
        """Une vérification autorisée sans création de tâche, après clic administrateur."""
        async with self.configuration.read():
            row = self.interactions.before(ident)
            if not row:
                return
            if not self.interaction_current(row):
                self.interactions.discard_before(ident)
                return
            instance = self.registry.get(row["provider"])
            if instance is None:
                return
            fp = self.interaction_fingerprint(instance, row["profile"])
            request = self.interactions.claim_before(ident, fp)
            if request is None:
                return
            self._confirmed(instance.id)
            success = False
            try:
                asking = self.profiles.get(row["profile"])
                request_profile(asking)
                if row["kind"] == "search":
                    query = SearchQuery.model_validate_json(row["payload"])
                    profile = self.profiles[row["profile"]]
                    if instance.id in {
                        i.id for i in self.engine.instances_for(profile, query.media_type)
                    }:
                        result = await self.engine.provider_results(
                            instance, query, publish=False, refresh=True, resume=request
                        )
                        success = result.report.ok and bool(result.items)
                else:
                    member = self.engine.load(row["member_id"])
                    if member:
                        policy = await self.download_policy()
                        qualified = await self.resolver.qualify(
                            [member],
                            frozenset({ResolutionState.HOSTER_LINK}),
                            fresh=True,
                            resumes={member.id: request},
                            accept=accept_download(policy),
                        )
                        success = qualified.usable
            except Exception as exc:
                log.warning("reprise de %s : %s", instance.id, type(exc).__name__)
            if (
                self.interaction_current(row)
                and self.interaction_fingerprint(instance, row["profile"]) == fp
                and self.interactions.finish_before(request, success, fp)
            ):
                self.db.execute(
                    "DELETE FROM provider_cache WHERE provider=? "
                    "AND state IN ('empty','partial','error')",
                    (instance.id,),
                )
                if row["kind"] == "qualification":
                    self.resolver.forget_resolutions(row["member_id"])
                    self.resolver.forget_member(row["member_id"])
                self.engine.forget_previews()
                self.resolver.forget_failures(instance.id)
                self.engine.breaker.reset(instance.id, keep_rate_limit=True)

    async def _interaction_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.interactions.expire()
                rows = self.db.fetchall(
                    "SELECT id FROM interactions WHERE kind!='delivery' AND state='resume' "
                    "ORDER BY created_at LIMIT 4"
                )
                await asyncio.gather(*(self.retry_before(row["id"]) for row in rows))
            except Exception as exc:  # la boucle ne doit pas mourir
                log.error("boucle d'interactions : %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), 1)
            except TimeoutError:
                pass

    def siblings(self, item: Stored, profile: Profile) -> list[Stored]:
        """La release et ses éditions identiques chez d'autres fournisseurs ;
        vide si le profil ou ses fournisseurs ne l'admettent plus.
        """
        if not self.engine.admits(profile, item, output="download"):
            return []
        rows = self.db.fetchall(
            "SELECT id FROM releases WHERE media_type = ? AND season IS ? AND superseded = 0 "
            "AND (norm_title = (SELECT norm_title FROM releases WHERE id = ?) "
            "OR (imdb_id IS NOT NULL AND imdb_id = ?) OR (tmdb_id IS NOT NULL AND tmdb_id = ?)) "
            "ORDER BY provider, id",
            (
                item.release.type,
                item.release.season,
                item.id,
                item.release.imdb_id,
                item.release.tmdb_id,
            ),
        )
        stored = [
            s
            for row in rows
            if (s := self.engine.load(row["id"]))
            and self.engine.admits(profile, s, output="download")
        ]
        # Le primaire reste la référence, même si sa position a changé en base.
        stored = [item, *(s for s in stored if s.id != item.id)]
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
        if not self.engine.admits(profile, item, output="download"):
            return [], "hors_profil"
        policy = await self.download_policy()
        if not policy.allowed:
            return [], policy.reason
        members = self.siblings(item, profile)
        eligible = []
        waiting = False
        resumes: dict[str, InteractionResume] = {}
        for member in members:
            instance = self.registry.get(member.release.provider)
            if instance:
                blocked, resume = self.interactions.decision(
                    release_id,
                    profile_id,
                    member.id,
                    self.interaction_fingerprint(instance, profile_id),
                )
                if blocked:
                    waiting = True
                    continue
                if resume is not None:
                    resumes[member.id] = resume
                    self._confirmed(instance.id)
            eligible.append(member)
        with profile_allows(profile):
            result = await self.resolver.qualify(
                eligible,
                frozenset({ResolutionState.HOSTER_LINK}),
                fresh=True,
                accept=accept_download(policy),
                **({"resumes": resumes} if resumes else {}),
            )
        # Une confirmation arrive parfois après l'expiration ou l'annulation.
        late = {
            member for member, request in resumes.items() if not self.interactions.checking(request)
        }
        waiting |= bool(late)
        if refused := self.refusal(release_id, profile_id):  # apparu pendant la vérification
            return [], refused
        # Un miroir peut être retiré pendant la qualification d'un autre.
        result.packages = [
            package
            for package in result.packages
            if package.member.id not in late and not self.refusal(package.member.id, profile_id)
        ]
        links = one_package_per_hoster(result, self.hoster_directory())
        if links:
            for package in result.packages:
                if package.member.id not in resumes:
                    continue
                provider = package.member.release.provider
                self.db.execute(
                    "DELETE FROM provider_cache WHERE provider=? "
                    "AND state IN ('empty','partial','error')",
                    (provider,),
                )
                self.resolver.forget_resolutions(package.member.id)
                self.resolver.forget_failures(provider)
                self.engine.breaker.reset(provider, keep_rate_limit=True)
            self.interactions.close(release_id, profile_id)
            return links, ""
        for member in eligible:
            if member.id in late:
                continue
            signal = result.interactions.get(member.id)
            # Une réponse vide / en panne après l'action ne valide rien.
            if signal is None and member.id in resumes:
                signal = resumes[member.id].signal
                waiting = True
            instance = self.registry.get(member.release.provider)
            if signal and instance and not self.refusal(member.id, profile_id):
                self.interactions.record(
                    release_id,
                    profile_id,
                    member.id,
                    instance.id,
                    self.interaction_fingerprint(instance, profile_id),
                    signal,
                    self.interactions.fingerprint(instance),
                )
        if waiting or result.interactions:
            return [], "interaction_required"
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
        admitted = self.engine.admits(profile, item, output="download")
        return "" if admitted else "hors_profil"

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
        await self.renderer.negotiate()
        await self.registry.start()
        if self.capabilities is not None:
            self._tasks.append(asyncio.create_task(self.capabilities.run_forever(self._stop)))
        if self.stream is not None:
            self._tasks.append(asyncio.create_task(self.stream.run_forever(self._stop)))
        if self.rdt is not None:
            self._tasks.append(asyncio.create_task(self.delivery.run_forever(self._stop)))
        self._tasks.append(asyncio.create_task(self._housekeeping()))
        self._tasks.append(asyncio.create_task(self._interaction_loop()))
        self._tasks.append(asyncio.create_task(self._watch_configuration()))

    def _record_sources(self, providers: dict[str, Instance]) -> set[str]:
        """Retirer les références des sources dont le contexte a changé,
        y compris après un arrêt. Ne jamais effacer les tâches RDT ni les secrets.
        """
        current = {name: instance.source_fingerprint for name, instance in providers.items()}
        row = self.db.fetchone("SELECT value FROM kv WHERE key = 'config:sources'")
        if row:
            previous = json.loads(row["value"])
            changed = {
                name
                for name in set(previous) | set(current)
                if name not in previous
                or name not in providers
                or previous[name] not in providers[name].source_variants
            }
        else:
            # Première mise à jour : l'ancienne base ne possède pas de preuve
            # du contexte fournisseur. Ces références devront être réindexées.
            changed = {
                r["provider"] for r in self.db.fetchall("SELECT DISTINCT provider FROM releases")
            }
        for name in changed:
            self.db.execute(
                "DELETE FROM observed WHERE release_id IN "
                "(SELECT id FROM releases WHERE provider = ?)",
                (name,),
            )
            self.db.execute("UPDATE releases SET superseded = 1 WHERE provider = ?", (name,))
            # Seul le cache des fournisseurs modifiés est invalidé.
            self.db.execute("DELETE FROM provider_cache WHERE provider = ?", (name,))
        if changed:
            self.db.execute("DELETE FROM search_cache")
            self.db.execute("DELETE FROM kv WHERE key = 'rss' OR key LIKE 'page:%'")
        self.db.execute(
            "INSERT OR REPLACE INTO kv (key, value, expires_at) VALUES ('config:sources', ?, NULL)",
            (json.dumps(current, sort_keys=True),),
        )
        return changed

    def _observe_configuration(self) -> Snapshot:
        return snapshot(self.settings.config_dir, self.settings.profiles_dir)

    async def _watch_configuration(self) -> None:
        # Deux observations identiques évitent de charger un fichier en cours
        # d'écriture. Une sauvegarde invalide n'écrase jamais le dernier état valide.
        previous = self._config_snapshot
        attempted = self._config_snapshot
        last_attempt = 0.0
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), self.settings.config_reload_seconds)
                return
            except TimeoutError:
                pass
            try:
                observed = self._observe_configuration()
                if (
                    observed == previous
                    and observed != self._config_snapshot
                    and (observed != attempted or time.monotonic() - last_attempt >= 60)
                ):
                    attempted = observed
                    last_attempt = time.monotonic()
                    await self.reload_configuration(observed)
                elif observed == self._config_snapshot:
                    attempted = observed
                    self.config_reload["last_error"] = ""
                previous = observed
            except (OSError, ValueError) as exc:
                self.config_reload["last_error"] = type(exc).__name__

    async def reload_configuration(self, observed: Snapshot) -> bool:
        """Préparer hors du chemin des requêtes, puis basculer sans état intermédiaire."""
        async with self._reload_lock:
            if observed == self._config_snapshot:
                return False
            staged = ProviderRegistry(
                self.limiter, self.renderer, self.settings.ddl_search_language, self.inspection
            )
            retired: list[Instance] = []
            try:
                if any(
                    old is not None and new is None
                    for old, new in zip(self._config_snapshot, observed, strict=True)
                ):
                    raise ValueError("configuration manquante")
                profiles = self.profiles
                if observed[0] != self._config_snapshot[0]:
                    profiles = parse_profiles(observed[0], strict=True)

                providers = self.registry.instances
                changed: set[str] = set()
                if observed[1] != self._config_snapshot[1]:
                    staged.load(
                        self.settings.config_dir,
                        self._extra_providers,
                        content=observed[1],
                        strict=True,
                    )
                    if staged.errors:
                        raise ValueError("configuration fournisseur invalide")
                    providers = dict(staged.instances)
                    for name, old in self.registry.instances.items():
                        new = providers.get(name)
                        if (
                            new
                            and new.fingerprint == old.fingerprint
                            and new.declared == old.declared
                            and new.search_language == old.search_language
                            and new.language_origin == old.language_origin
                        ):
                            await staged.close_instance(new)
                            staged.instances.pop(name)
                            providers[name] = old
                        else:
                            retired.append(old)
                    changed = {
                        name
                        for name in set(providers) | set(self.registry.instances)
                        if providers.get(name) is not self.registry.instances.get(name)
                    }
                    await staged.start()
                    if any(not instance.healthy for instance in staged.instances.values()):
                        raise RuntimeError("initialisation fournisseur")

                async with self.configuration.write():
                    if self._stop.is_set() or self._observe_configuration() != observed:
                        return False
                    with self.db.transaction():
                        # Les filtres s'appliquent à la lecture : un profil modifié
                        # n'invalide aucun résultat de fournisseur.
                        self.db.execute("DELETE FROM kv WHERE key = 'rss' OR key LIKE 'page:%'")
                        self._record_sources(providers)
                    self.profiles = profiles
                    self.registry.instances = providers
                    # Les autorisations de rendu retirées cessent tout de suite.
                    for old in retired:
                        if old.renderer is not None:
                            old.renderer.revoke()
                    if observed[1] != self._config_snapshot[1]:
                        self.registry.errors = {}
                    self._config_snapshot = observed
                    self.engine.forget_previews()
                    staged.instances.clear()  # les nouveaux objets appartiennent au registre actif
                    for name in changed:
                        self.engine.last_reports.pop(name, None)
                        self.engine.breaker.reset(name, keep_rate_limit=True)
                        if name not in providers:
                            self.engine.metrics.forget(name)
                            self.renderer.forget(name)
                    if changed:
                        await self.resolver.reset_provider_state(changed)
                    self.config_reload = {
                        "generation": int(str(self.config_reload["generation"])) + 1,
                        "last_success_at": int(time.time()),
                        "last_error": "",
                    }
                    log.info("configuration rechargée (%d fournisseur(s) modifié(s))", len(changed))
                for instance in retired:
                    try:
                        await self.registry.close_instance(instance)
                    except Exception as exc:
                        log.warning("fermeture fournisseur ancien (%s)", type(exc).__name__)
                return True
            except Exception as exc:
                # Ne jamais afficher une valeur de configuration ni un secret.
                self.config_reload["last_error"] = type(exc).__name__
                log.warning(
                    "rechargement refusé (%s), configuration active conservée", type(exc).__name__
                )
                return False
            finally:
                await staged.close()

    async def _housekeeping(self) -> None:
        while not self._stop.is_set():
            self.db.purge_expired()
            self.interactions.expire()
            self.interactions.purge()
            try:
                await asyncio.wait_for(self._stop.wait(), 600)
            except TimeoutError:
                pass

    async def close(self) -> None:
        self._stop.set()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.registry.close()
        await self.resolver.close()
        if self.inspection is not None:
            await self.inspection.close()
        await self.metadata.close()
        if self.capabilities is not None:
            await self.capabilities.close()
        if self.stream is not None:
            await self.stream.close()
        for account in self.debrid_accounts:
            await account.close()
        for client in (self.renderer, self.rdt, self._webhook):
            if client is not None:
                await client.close()
        self.db.close()
