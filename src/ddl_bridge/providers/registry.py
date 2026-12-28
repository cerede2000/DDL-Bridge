"""Chargement des instances de fournisseurs depuis ``/config/providers.yaml``.

- types intégrés : ``json_catalog``, ``http_index``, ``internet_archive``,
  ``remote_http`` ;
- plugin externe : dossier ``/config/providers/<type>/`` avec ``manifest.yaml``,
  chargé seulement si l'instance porte ``trusted: true``. Aucun ``pip``.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ddl_bridge.net.http import DomainLimiter, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.sdk import Provider, ProviderContext, ProviderManifest

log = logging.getLogger("ddl_bridge.providers")
BUILTIN_DIR = Path(__file__).parent / "builtin"
BUILTIN_TYPES = ("json_catalog", "http_index", "internet_archive", "remote_http")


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
    config: dict[str, Any] = Field(default_factory=dict)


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
    healthy: bool = True
    detail: str = ""
    stats: dict[str, Any] = field(default_factory=dict)


def _load_class(directory: Path, entrypoint: str, module_name: str) -> type[Provider]:
    module_part, _, class_name = entrypoint.partition(":")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", module_part) or not class_name:
        raise ValueError("entrypoint invalide")
    path = directory / f"{module_part}.py"
    spec = importlib.util.spec_from_file_location(
        module_name, path, submodule_search_locations=[str(directory)]
    )
    if spec is None or spec.loader is None:
        raise ValueError("module introuvable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    cls = getattr(module, class_name)
    if not (isinstance(cls, type) and issubclass(cls, Provider)):
        raise ValueError("la classe n'hérite pas de Provider")
    return cls


def _secrets_digest(conf: InstanceConfig) -> str:
    """Empreinte des fichiers de secrets désignés : les changer change les droits."""
    digests = []
    for key, value in sorted(conf.config.items()):
        if key.endswith("_file") and value and Path(str(value)).is_file():
            digests.append(hashlib.sha256(Path(str(value)).read_bytes()).hexdigest())
    return "".join(digests)


class ProviderRegistry:
    def __init__(self, limiter: DomainLimiter) -> None:
        self.limiter = limiter
        self.instances: dict[str, Instance] = {}
        self.errors: dict[str, str] = {}

    def load(self, config_dir: Path, extra: list[dict] | None = None) -> None:
        entries: list[dict] = list(extra or [])
        path = config_dir / "providers.yaml"
        if path.is_file():
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            entries += data.get("providers") or []
        for raw in entries:
            name = str(raw.get("id", "?"))[:40]
            try:
                conf = InstanceConfig.model_validate(raw)
                if not conf.enabled:
                    continue
                if conf.id in self.instances:
                    raise ValueError("identifiant en double")
                self.instances[conf.id] = self._build(conf, config_dir)
            except ValidationError as exc:
                # Champ et type seulement : la valeur peut être un secret.
                fields = "; ".join(
                    f"{'.'.join(map(str, e['loc']))} ({e['type']})" for e in exc.errors()
                )
                self.errors[name] = f"ValidationError: {fields}"
                log.error("fournisseur %s non chargé (configuration)", name)
            except Exception as exc:
                self.errors[name] = f"{type(exc).__name__}: {exc}"
                log.error("fournisseur %s non chargé (%s)", name, type(exc).__name__)

    def _build(self, conf: InstanceConfig, config_dir: Path) -> Instance:
        if conf.type in BUILTIN_TYPES:
            directory = BUILTIN_DIR / conf.type
            module_name = f"ddl_bridge.providers.builtin.{conf.type}.provider"
        else:
            directory = config_dir / "providers" / conf.type
            module_name = f"ddl_bridge_plugins_{conf.type.replace('-', '_')}"
            if not conf.trusted:
                raise ValueError("plugin externe : « trusted: true » requis après relecture")
        manifest = ProviderManifest.load(directory / "manifest.yaml")
        missing = [m for m in manifest.dependencies if importlib.util.find_spec(m) is None]
        if missing:
            raise ValueError(f"dépendances absentes : {', '.join(missing)}")
        cls = _load_class(directory, manifest.entrypoint, module_name)
        config = cls.config_model.model_validate(conf.config)
        domains = list(manifest.domains) + list(conf.domains)
        private = set(conf.private_hosts)
        # Les domaines déduits de la configuration (URL d'une intégration).
        derived = getattr(config, "derived_domains", None)
        if callable(derived):
            domains += derived()
        policy = HostPolicy(tuple(dict.fromkeys(domains)), frozenset(private))
        timeout = conf.timeout_seconds or manifest.timeout_seconds
        http = SafeHttp(policy, self.limiter, timeout=timeout)
        context = ProviderContext(
            conf.id, config, http, logging.getLogger(f"ddl_bridge.provider.{conf.id}")
        )
        fingerprint = hashlib.sha256(
            f"{conf.model_dump_json()}{manifest.model_dump_json()}{_secrets_digest(conf)}".encode()
        ).hexdigest()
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
            try:
                await instance.provider.close()
            except Exception as exc:
                log.warning("fermeture de %s : %s", instance.id, type(exc).__name__)
            await instance.http.close()

    def get(self, provider_id: str) -> Instance | None:
        return self.instances.get(provider_id)

    def enabled(self, allowed: tuple[str, ...] = ()) -> list[Instance]:
        return [i for i in self.instances.values() if not allowed or i.id in allowed]
