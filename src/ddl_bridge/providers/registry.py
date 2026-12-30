"""Chargement des instances de fournisseurs depuis ``/config/providers.yaml``.

- types intégrés : ``json_catalog``, ``http_index``, ``internet_archive``,
  ``remote_http`` ;
- plugin externe : dossier ``/config/providers/<type>/`` avec ``manifest.yaml``,
  chargé seulement si l'instance porte ``trusted: true``. Aucun ``pip``.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.util
import logging
import os
import re
import sys
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator

from ddl_bridge.integrations.debrid_inspection import InspectionBinding
from ddl_bridge.integrations.debrid_service import (
    CountingSession,
    DebridHub,
    PrivateLink,
    allowed_by_profile,
)
from ddl_bridge.language import DEFAULT_SEARCH_LANGUAGE, normalize_language
from ddl_bridge.net.http import DomainLimiter, SafeHttp
from ddl_bridge.net.safety import BlockedDestination, HostPolicy, host_matches
from ddl_bridge.resolve.renderer import RenderRules, RenderService, ScopedRenderer, page_key
from ddl_bridge.sdk import Provider, ProviderContext, ProviderManifest
from ddl_bridge.sdk.contracts import MediaType
from ddl_bridge.sdk.debrid import DebridSource, Inspection, InspectionIntent
from ddl_bridge.sdk.manifest import INSPECTION

log = logging.getLogger("ddl_bridge.providers")
BUILTIN_DIR = Path(__file__).parent / "builtin"
BUILTIN_TYPES = ("json_catalog", "http_index", "internet_archive", "remote_http")


class RegistryError(ValueError):
    """Fixed, non-sensitive registry error (not arbitrary plugin text)."""


class InstanceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,40}$")
    type: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,40}$")
    enabled: bool = False
    trusted: bool = False
    domains: tuple[str, ...] = ()
    private_hosts: tuple[str, ...] = ()
    timeout_seconds: float | None = Field(default=None, gt=0, le=60)
    allow_render: bool = False
    # Préqualification des fichiers par le noyau (SDK 1.2). Les domaines des pages
    # intermédiaires sont désignés par l'administrateur, jamais par le plugin.
    allow_debrid_inspection: StrictBool = False
    debrid_inspection_hosts: tuple[str, ...] = Field(default=(), max_length=50)
    # Politique de rendu (0.6.0), facultative et seulement restrictive, sauf
    # ``render_turnstile_test`` qui ne tolère que les clés d'essai de Cloudflare.
    render_pages: tuple[str, ...] = Field(default=(), max_length=20)
    render_wait_seconds: int = Field(default=0, ge=0, le=10)
    render_turnstile_test: StrictBool = False
    allow_http2: StrictBool = False
    config: dict[str, Any] = Field(default_factory=dict)
    interaction_url: str = ""
    # Sans effet depuis la 0.5.0 (navigateur manuel retiré) : toujours accepté
    # pour qu'un providers.yaml existant reste valide.
    interaction_browser_hosts: tuple[str, ...] = ()
    # Langue des titres cherchés chez ce fournisseur ; absente : groupe puis globale.
    search_language: str | None = None

    @field_validator("search_language")
    @classmethod
    def _search_language(cls, value: str | None) -> str | None:
        return normalize_language(value) if value and value.strip() else None

    @field_validator("debrid_inspection_hosts")
    @classmethod
    def _inspection_hosts(cls, hosts: tuple[str, ...]) -> tuple[str, ...]:
        found = tuple(host.strip().lower().rstrip(".") for host in hosts)
        for host in found:
            # Un nom de domaine public : ni adresse, ni nom local, ni joker.
            if not re.fullmatch(r"(?:[a-z0-9-]{1,63}\.)+[a-z][a-z0-9-]{1,62}", host):
                raise ValueError("debrid_inspection_hosts : des noms de domaine")
        return found

    @field_validator("render_pages")
    @classmethod
    def _render_pages(cls, pages: tuple[str, ...]) -> tuple[str, ...]:
        for page in pages:
            parts = urlsplit(page)
            if (
                parts.scheme not in ("http", "https")
                or not parts.hostname
                or parts.username
                or parts.password
                or parts.query
                or parts.fragment
                or not parts.path.startswith("/")
                or any(c.isspace() for c in page)
                or page_key(page) is None
            ):
                raise ValueError("render_pages : des adresses http(s) avec chemin, sans paramètres")
        return pages

    @field_validator("interaction_url")
    @classmethod
    def _interaction_url(cls, value: str) -> str:
        # Page officielle configurée par l'administrateur, jamais un lien de
        # téléchargement, un callback, une URL avec secret ou des paramètres.
        if value:
            parts = urlsplit(value)
            if (
                parts.scheme != "https"
                or not parts.hostname
                or parts.username
                or parts.password
                or parts.query
                or parts.fragment
                or parts.port not in (None, 443)
                or any(c.isspace() or c in "\\" for c in value)
            ):
                raise ValueError("interaction_url doit être une page HTTPS sans paramètres")
        return value


class GroupConfig(BaseModel):
    """Des fournisseurs qui partagent une langue de recherche."""

    model_config = ConfigDict(extra="forbid")

    providers: tuple[str, ...]
    search_language: str | None = None

    @field_validator("search_language")
    @classmethod
    def _search_language(cls, value: str | None) -> str | None:
        return normalize_language(value) if value and value.strip() else None


def _group_languages(raw: object, known: set[str]) -> tuple[dict[str, list], dict[str, str]]:
    """(fournisseur → [(groupe, langue)], erreurs par groupe)."""
    languages: dict[str, list[tuple[str, str]]] = {}
    errors: dict[str, str] = {}
    if raw is None:
        return languages, errors
    if not isinstance(raw, dict):
        raise ValueError("groups doit associer un nom à un groupe")
    for name, entry in raw.items():
        label = f"groupe {name}" if re.fullmatch(r"[a-z0-9_-]{1,41}", str(name)) else "groupe ?"
        try:
            group = GroupConfig.model_validate(entry)
        except ValidationError as exc:
            fields = "; ".join(
                f"{'.'.join(map(str, e['loc']))} ({e['type']})" for e in exc.errors()
            )
            errors[label] = f"ValidationError: {fields}"
            continue
        if unknown := [p for p in group.providers if p not in known]:
            errors[label] = f"fournisseur(s) inconnu(s) : {', '.join(unknown)[:200]}"
        if group.search_language:
            for provider in group.providers:
                languages.setdefault(provider, []).append((str(name), group.search_language))
    return languages, errors


def _effective_language(
    conf: InstanceConfig, groups: list[tuple[str, str]], default: str
) -> tuple[str, str]:
    """(langue, origine) : fournisseur, puis groupe, puis réglage global."""
    if conf.search_language:
        return conf.search_language, "fournisseur"
    if not groups:
        return default, "global"
    if len({language for _, language in groups}) > 1:
        listed = ", ".join(f"{name} ({language})" for name, language in groups)
        raise RegistryError(
            f"search_language ambiguë : groupes {listed} ; la définir sur le fournisseur"
        )
    return groups[0][1], f"groupe {groups[0][0]}"


@dataclass
class Instance:
    id: str
    type: str
    manifest: ProviderManifest
    provider: Provider
    http: SafeHttp
    policy: HostPolicy
    timeout: float
    allow_render: bool = False
    fingerprint: str = ""  # configuration et version, pour le cache de recherche
    code_digest: str = ""  # code d'un plugin externe, pour le seul cache
    secrets: Callable[[], str] = lambda: ""  # contenu actuel des secrets désignés
    declared: dict[str, Any] = field(default_factory=dict)  # réglages de l'instance
    healthy: bool = True
    detail: str = ""
    stats: dict[str, Any] = field(default_factory=dict)
    module_name: str | None = None
    renderer: ScopedRenderer | None = None
    search_language: str = DEFAULT_SEARCH_LANGUAGE
    language_origin: str = "global"
    search_titles: bool = False  # sait chercher le titre demandé, avec replis
    source_fingerprint: str = ""  # ce que les images précédentes comparent
    source_variants: frozenset[str] = frozenset()  # la même source, rendu ou non
    render_cache_key: str = ""  # réglages du rendu : hors de l'identité des releases
    hub: DebridHub | None = None  # préqualification autorisée pour cette instance
    inspection: InspectionBinding | None = None  # sa façade SDK
    inspection_hosts: tuple[str, ...] = ()
    active: bool = True  # faux dès que l'instance est retirée

    def inspection_key(self, media_type: MediaType | str | None = None) -> str:
        """Ce qui sépare les résultats obtenus avec ou sans préqualification ;
        vide pour les instances qui n'en ont pas, dont les clés ne changent pas."""
        if self.hub is None:
            return ""
        return f"inspection:{self.hub.generation}:{int(allowed_by_profile(media_type))}"

    def inspection_session(
        self,
        intent: InspectionIntent,
        timeout: float,
        *,
        private: dict[str, PrivateLink] | None = None,
        reuse: bool = True,
        media_type: MediaType | str | None = None,
    ) -> CountingSession | None:
        """Une portée d'opération ; ``private`` reçoit les liens que seul le
        noyau peut utiliser."""
        hub = self.hub
        if hub is None or not allowed_by_profile(media_type):
            return None
        generation = hub.generation
        scope = f"{self.id}:{self.fingerprint}"

        async def authorize(source: DebridSource) -> bool:
            host = (urlsplit(source.url).hostname or "").lower()
            declared = any(host_matches(host, d) for d in self.inspection_hosts)
            # Une page intermédiaire : seulement les domaines désignés.
            return declared or (source.kind == "standard" and hub.allows_standard(host))

        async def backend(source: DebridSource) -> Inspection:
            record = await hub.lookup(scope, source, reuse=reuse)
            if private is not None:
                private.update(record.links)
            return record.inspection

        return CountingSession(
            intent=intent,
            authorize=authorize,
            backend=backend,
            is_current=lambda: self.active and not hub.closed and hub.generation == generation,
            timeout_seconds=min(max(timeout, 0.1), 60.0),
            max_requests=hub.max_per_operation,
        )

    @asynccontextmanager
    async def inspecting(
        self,
        intent: InspectionIntent,
        timeout: float,
        media_type: MediaType | str | None = None,
    ) -> AsyncIterator[CountingSession | None]:
        """Ouvrir ``context.debrid`` au plugin le temps d'une opération du noyau.
        Sans autorisation, il répond « disabled »."""
        session = (
            self.inspection_session(intent, timeout, media_type=media_type)
            if self.inspection
            else None
        )
        if session is None:
            yield None
            return
        async with self.inspection.use(session):  # type: ignore[union-attr]
            yield session


def _load_class(directory: Path, entrypoint: str, module_name: str) -> type[Provider]:
    module_part, _, class_name = entrypoint.partition(":")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", module_part) or not class_name:
        raise RegistryError("entrypoint invalide")
    path = directory / f"{module_part}.py"
    spec = importlib.util.spec_from_file_location(
        module_name, path, submodule_search_locations=[str(directory)]
    )
    if spec is None or spec.loader is None:
        raise RegistryError("module introuvable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
        cls = getattr(module, class_name)
        if not (isinstance(cls, type) and issubclass(cls, Provider)):
            raise RegistryError("la classe n'hérite pas de Provider")
        return cls
    except BaseException:
        _forget_module(module_name)
        raise


def _forget_module(prefix: str) -> None:
    for name in list(sys.modules):
        if name == prefix or name.startswith(prefix + "."):
            sys.modules.pop(name, None)


def _code_digest(directory: Path) -> str:
    """Un plugin corrigé ne doit pas resservir ses anciens résultats en cache."""
    digest = hashlib.sha256()
    for path in sorted(directory.glob("*.py")):
        digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def _secrets_digest(conf: InstanceConfig) -> str:
    """Empreinte des fichiers de secrets désignés : les changer change les droits."""
    digests = []
    for key, value in sorted(conf.config.items()):
        if key.endswith("_file") and value and Path(str(value)).is_file():
            try:
                digests.append(hashlib.sha256(Path(str(value)).read_bytes()).hexdigest())
            except OSError:
                digests.append("illisible")
        if key.endswith("_env") and isinstance(value, str) and value in os.environ:
            digests.append(hashlib.sha256(os.environ[value].encode()).hexdigest())
    return "".join(digests)


class ProviderRegistry:
    def __init__(
        self,
        limiter: DomainLimiter,
        renderer: RenderService | None = None,
        search_language: str = DEFAULT_SEARCH_LANGUAGE,
        hub: DebridHub | None = None,
    ) -> None:
        self.limiter = limiter
        self.hub = hub
        self.renderer = renderer or RenderService()
        self.search_language = search_language
        self.instances: dict[str, Instance] = {}
        self.errors: dict[str, str] = {}

    def load(
        self,
        config_dir: Path,
        extra: list[dict] | None = None,
        *,
        content: bytes | None = None,
        strict: bool = False,
    ) -> None:
        entries: list[dict] = list(extra or [])
        path = config_dir / "providers.yaml"
        if not strict and content is None and path.is_file():
            content = path.read_bytes()
        if content is not None:
            data = yaml.safe_load(content)
            if data is None and not strict:
                data = {"providers": []}
            if not isinstance(data, dict) or not {"providers"} <= set(data) <= {
                "providers",
                "groups",
            }:
                raise ValueError("document providers invalide")
            if not isinstance(data["providers"], list):
                raise ValueError("providers doit être une liste")
            entries += data["providers"]
        known = {str(raw.get("id")) for raw in entries if isinstance(raw, dict)}
        groups, group_errors = _group_languages(
            data.get("groups") if content is not None and data else None, known
        )
        self.errors.update(group_errors)
        seen: set[str] = set()
        for raw in entries:
            if not isinstance(raw, dict):
                self.errors["?"] = "entrée fournisseur invalide"
                continue
            raw_id = raw.get("id")
            name = (
                raw_id
                if isinstance(raw_id, str) and re.fullmatch(r"[a-z0-9_-]{1,41}", raw_id)
                else "?"
            )
            try:
                conf = InstanceConfig.model_validate(raw)
                if conf.id in seen:
                    raise RegistryError("identifiant en double")
                seen.add(conf.id)
                if not conf.enabled:
                    continue
                language = _effective_language(conf, groups.get(conf.id, []), self.search_language)
                instance = self._build(conf, config_dir)
                instance.search_language, instance.language_origin = language
                self.instances[conf.id] = instance
            except ValidationError as exc:
                # Champ et type seulement : la valeur peut être un secret.
                fields = "; ".join(
                    f"{'.'.join(map(str, e['loc']))} ({e['type']})" for e in exc.errors()
                )
                self.errors[name] = f"ValidationError: {fields}"
                log.error("fournisseur %s non chargé (configuration)", name)
            except RegistryError as exc:
                self.errors[name] = str(exc)
                log.error("fournisseur %s non chargé (configuration)", name)
            except Exception as exc:
                self.errors[name] = type(exc).__name__
                log.error("fournisseur %s non chargé (%s)", name, type(exc).__name__)

    def _build(self, conf: InstanceConfig, config_dir: Path) -> Instance:
        if conf.type in BUILTIN_TYPES:
            directory = BUILTIN_DIR / conf.type
            module_name = f"ddl_bridge.providers.builtin.{conf.type}.provider"
        else:
            directory = config_dir / "providers" / conf.type
            module_name = f"ddl_bridge_plugins_{conf.type.replace('-', '_')}_{uuid.uuid4().hex}"
            if not conf.trusted:
                raise RegistryError("plugin externe : « trusted: true » requis après relecture")
        manifest = ProviderManifest.load(directory / "manifest.yaml")
        missing = [m for m in manifest.dependencies if importlib.util.find_spec(m) is None]
        if missing:
            raise RegistryError(f"dépendances absentes : {', '.join(missing)}")
        # Les modules externes sont isolés par instance : un rechargement
        # n'écrase pas les imports relatifs d'un fournisseur encore utilisé.
        if conf.type in BUILTIN_TYPES:
            module_part, _, class_name = manifest.entrypoint.partition(":")
            if module_part != "provider":
                raise RegistryError("entrypoint intégré invalide")
            cls = getattr(importlib.import_module(module_name), class_name)
        else:
            cls = _load_class(directory, manifest.entrypoint, module_name)
        try:
            config = cls.config_model.model_validate(conf.config)
        except Exception:
            if conf.type not in BUILTIN_TYPES:
                _forget_module(module_name)
            raise
        domains = list(manifest.domains) + list(conf.domains)
        private = set(conf.private_hosts)
        # Les domaines déduits de la configuration (URL d'une intégration).
        derived = getattr(config, "derived_domains", None)
        if callable(derived):
            domains += derived()
        policy = HostPolicy(tuple(dict.fromkeys(domains)), frozenset(private))
        if conf.interaction_url:
            # Aucun accès à une exception réseau privée pour l'interface.
            HostPolicy(policy.allowed_domains).check_url(conf.interaction_url)
        timeout = conf.timeout_seconds or manifest.timeout_seconds
        http = SafeHttp(
            policy,
            self.limiter,
            timeout=timeout,
            allow_http2=conf.allow_http2,
            provider_id=conf.id,
        )
        for page in conf.render_pages:
            try:
                host = policy.check_url(page)
            except BlockedDestination:
                raise RegistryError("render_pages hors des domaines de l'instance") from None
            if urlsplit(page).scheme == "http" and host not in private:
                raise RegistryError("render_pages : https obligatoire hors private_hosts")
        if conf.render_turnstile_test and not (conf.allow_render and conf.render_pages):
            raise RegistryError("render_turnstile_test demande allow_render et render_pages")
        if conf.render_turnstile_test and not all(
            policy.check_url(page) in private for page in conf.render_pages
        ):
            raise RegistryError("render_turnstile_test : recette sur private_hosts uniquement")
        rules = RenderRules(conf.render_pages, conf.render_wait_seconds, conf.render_turnstile_test)
        renderer = self.renderer.scoped(conf.id, policy, conf.allow_render, rules)
        declares = INSPECTION in manifest.capabilities
        if conf.allow_debrid_inspection and not declares:
            raise RegistryError("allow_debrid_inspection : le plugin ne le demande pas")
        hub = self.hub if conf.allow_debrid_inspection else None
        binding = InspectionBinding() if hub is not None else None
        context = ProviderContext(
            conf.id,
            config,
            http,
            logging.getLogger(f"ddl_bridge.provider.{conf.id}"),
            renderer,
            binding.inspector if binding else None,
        )

        # La langue ne change pas l'identité d'une édition : hors de l'empreinte.
        # Absente des empreintes tant qu'elle n'est pas définie : une instance
        # existante garde la sienne à la mise à jour.
        render_policy = {"render_pages", "render_wait_seconds", "render_turnstile_test"}
        inspection_policy = {"allow_debrid_inspection", "debrid_inspection_hosts"}

        def digest(declared: InstanceConfig, *, source: bool = False) -> str:
            later = render_policy | inspection_policy
            unset = {n for n in later if getattr(declared, n) in ((), 0, False)}
            conf_json = declared.model_dump_json(
                exclude={"interaction_url", "interaction_browser_hosts", "search_language"}
                | (later if source else unset)
            )
            material = f"{conf_json}{manifest.model_dump_json()}{_secrets_digest(conf)}"
            return hashlib.sha256(material.encode()).hexdigest()

        # ``fingerprint`` sépare les caches. Les références, elles, ne sont
        # retirées que si la source change : ni le rendu JavaScript ni les
        # replis de titres ne changent ce qu'elle publie.
        fingerprint = digest(conf)
        stable = conf
        if "search_titles" in conf.config:
            kept = {k: v for k, v in conf.config.items() if k != "search_titles"}
            stable = conf.model_copy(update={"config": kept})
        source_fingerprint = digest(stable, source=True)
        source_variants = frozenset(
            digest(stable.model_copy(update={"allow_render": flag}), source=True)
            for flag in (False, True)
        )
        service = self.renderer
        render_cache_key = repr(
            (service.enabled, service.allowed_hosts, service.backend.timeout_ms)
            if service.backend
            else None
        )
        return Instance(
            conf.id,
            conf.type,
            manifest,
            cls(context),
            http,
            policy,
            timeout,
            conf.allow_render,
            fingerprint,
            code_digest="" if conf.type in BUILTIN_TYPES else _code_digest(directory),
            module_name=module_name if conf.type not in BUILTIN_TYPES else None,
            secrets=lambda: _secrets_digest(conf),
            declared=conf.model_dump(mode="json"),
            renderer=renderer,
            search_titles="search_titles" in manifest.capabilities
            or bool(getattr(config, "search_titles", False)),
            source_fingerprint=source_fingerprint,
            source_variants=source_variants,
            render_cache_key=render_cache_key,
            hub=hub,
            inspection=binding,
            inspection_hosts=conf.debrid_inspection_hosts,
        )

    async def start(self) -> None:
        async def _init(instance: Instance) -> None:
            try:
                await asyncio.wait_for(instance.provider.initialize(), instance.timeout)
            except Exception as exc:
                instance.healthy, instance.detail = False, type(exc).__name__
                log.warning("initialisation de %s : %s", instance.id, type(exc).__name__)

        await asyncio.gather(*(_init(i) for i in self.instances.values()))

    async def close(self) -> None:
        for instance in self.instances.values():
            await self.close_instance(instance)

    @staticmethod
    async def close_instance(instance: Instance) -> None:
        instance.active = False
        if instance.renderer is not None:
            instance.renderer.revoke()
        try:
            await asyncio.wait_for(instance.provider.close(), instance.timeout)
        except Exception as exc:
            log.warning("fermeture de %s : %s", instance.id, type(exc).__name__)
        try:
            await instance.http.close()
        except Exception as exc:
            log.warning("fermeture HTTP de %s : %s", instance.id, type(exc).__name__)
        finally:
            if prefix := instance.module_name:
                _forget_module(prefix)

    def get(self, provider_id: str) -> Instance | None:
        return self.instances.get(provider_id)

    def enabled(self, allowed: tuple[str, ...] = ()) -> list[Instance]:
        return [i for i in self.instances.values() if not allowed or i.id in allowed]
