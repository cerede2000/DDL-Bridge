"""Réglages lus dans l'environnement. Tout secret accepte la forme ``_FILE``."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ddl_bridge.integrations.debrid_hosts import OFFICIAL_APIS
from ddl_bridge.language import DEFAULT_SEARCH_LANGUAGE, normalize_language

SECRET_NAMES = (
    "NEWZNAB_API_KEY",
    "ADMIN_API_KEY",
    "SIGNING_KEY",
    "STREMIO_TOKEN",
    "TMDB_API_KEY",
    "RDT_PASSWORD",
    "STREAM_ALLDEBRID_API_KEY",
    "DEBRID_INSPECTION_ALLDEBRID_API_KEY",
    "NOTIFY_WEBHOOK_URL",
    "MEDIAFLOW_API_PASSWORD",
)
DEFAULT_HOSTERS = (
    "rapidgator.net,rg.to,nitroflare.com,nitro.download,ddownload.com,ddl.to,"
    "1fichier.com,katfile.com,fikper.com,turbobit.net"
)
DEBRID_WITH_DDL = frozenset({"alldebrid", "realdebrid"})


def _csv(value: object) -> object:
    if isinstance(value, str):
        return tuple(part.strip().lower() for part in value.split(",") if part.strip())
    return value


class Settings(BaseModel):
    # Une erreur de configuration ne doit pas recopier un secret dans le journal.
    model_config = ConfigDict(hide_input_in_errors=True)

    data_dir: Path = Path("/data")
    config_dir: Path = Path("/config")
    # Dossier facultatif où la console écrit profiles.yaml ; /config peut alors
    # rester en lecture seule.
    profiles_dir: Path | None = None
    bind_host: str = "0.0.0.0"  # noqa: S104 - dans le conteneur ; l'hôte limite l'exposition
    port: int = 8787

    internal_url: str = "http://ddl-bridge:8787"  # vue par Prowlarr, Sonarr et Radarr
    public_url: str = "http://127.0.0.1:8787"  # vue par le lecteur Stremio
    release_base_url: str = ""  # identité RDT ; ne pas changer après le premier grab

    newznab_api_key: str = ""
    admin_api_key: str = ""
    signing_key: str = ""
    stremio_token: str = ""

    demo: bool = False
    log_level: str = "INFO"

    search_budget_seconds: float = Field(8.0, gt=0, le=60)
    cache_ttl_positive: int = 900
    cache_ttl_negative: int = 120
    cache_ttl_partial: int = 60
    cache_ttl_error: int | None = None  # erreur temporaire ; vide : cache_ttl_partial
    cache_ttl_resolution: int = 900  # verdict sur un lien
    cache_ttl_metadata: int = 7 * 86400
    cache_max_entries: int = Field(5000, ge=10, le=200_000)
    circuit_failure_threshold: int = Field(2, ge=1, le=100)
    circuit_cooldown_seconds: float = Field(300.0, ge=0, le=86400)  # 0 : désactivé
    circuit_max_cooldown_seconds: float = Field(3600.0, ge=0, le=86400)
    rss_refresh_seconds: int = 900
    config_reload_seconds: float = Field(2.0, ge=0.1, le=60)
    nzb_link_ttl_seconds: int = 14 * 86400
    max_qualify: int = 40  # vérifications neuves par fournisseur, en plus de la page
    qualify_budget_seconds: float = Field(20.0, gt=0, le=80)
    domain_concurrency: int = 2

    tmdb_api_key: str = ""
    tmdb_url: str = "https://api.themoviedb.org/3"
    cinemeta_enabled: bool = True
    cinemeta_url: str = "https://v3-cinemeta.strem.io"

    rdt_base_url: str = ""
    rdt_username: str = ""
    rdt_password: str = ""
    rdt_timeout: float = 10.0
    rdt_link_delivery_enabled: bool = False
    rdt_debrid_provider: str = "alldebrid"
    rdt_supported_hosters: tuple[str, ...] = tuple(DEFAULT_HOSTERS.split(","))
    rdt_categories: tuple[str, ...] = ("sonarr", "radarr")
    # auto : débrideur et hébergeurs lus sur RDT Client ; off : les deux réglages
    # ci-dessus seuls, comme avant la découverte.
    rdt_discovery: Literal["auto", "off"] = "auto"
    rdt_discovery_seconds: int = Field(300, ge=30, le=86400)
    # API publiques des débrideurs ; à ne remplacer que pour une recette.
    alldebrid_api_url: str = OFFICIAL_APIS["alldebrid"]
    realdebrid_api_url: str = OFFICIAL_APIS["realdebrid"]
    torbox_api_url: str = OFFICIAL_APIS["torbox"]
    debridlink_api_url: str = OFFICIAL_APIS["debridlink"]
    rdt_delivery_deadline_seconds: int = 86400
    rdt_poll_seconds: float = 5.0

    notify_webhook_url: str = ""

    admin_ui_enabled: bool = True  # console sous /admin, protégée par ADMIN_API_KEY
    admin_session_ttl: int = Field(8 * 3600, ge=300, le=7 * 86400)

    # Langue des titres cherchés ; surchargeable par fournisseur ou par groupe.
    ddl_search_language: str = DEFAULT_SEARCH_LANGUAGE
    # Langue demandée à TMDB ; vide : la langue de recherche globale.
    tmdb_language: str = ""

    flaresolverr_enabled: bool = False
    flaresolverr_url: str = "http://flaresolverr:8191/v1"
    flaresolverr_timeout_ms: int = Field(20000, ge=1, le=60000)
    flaresolverr_max_concurrency: int = Field(1, ge=1, le=16)
    flaresolverr_allowed_hosts: tuple[str, ...] = ()
    # Nom ou adresse du bridge vus de FlareSolverr, pour le filtre imposé à son
    # navigateur. Vide : l'adresse du bridge sur le réseau qu'ils partagent.
    flaresolverr_proxy_host: str = ""

    # Stream : hébergeurs débloqués à la lecture, avec une clé AllDebrid propre
    # au bridge. Jamais celle de RDT Client, et rien n'est envoyé à RDT.
    stream_alldebrid_enabled: bool = False
    stream_alldebrid_api_key: str = ""
    # Préqualification des fichiers (SDK 1.2) : une clé distincte, pour les seules
    # instances de providers.yaml qui l'autorisent. Rien n'est débloqué.
    debrid_inspection_enabled: bool = False
    debrid_inspection_alldebrid_api_key: str = ""
    debrid_inspection_max_per_search: int = Field(64, ge=4, le=1000)
    debrid_inspection_cache_seconds: int = Field(900, ge=60, le=3600)
    # Cache disque des lectures progressives : sur un volume à part.
    stream_cache_enabled: bool = False
    stream_cache_dir: Path = Path("/stream-cache")
    stream_cache_max_gib: float = Field(40, gt=0, le=100_000)
    stream_cache_session_max_gib: float = Field(20, gt=0, le=100_000)
    stream_cache_block_mib: int = Field(8, ge=1, le=64)
    stream_cache_readahead_seconds: int = Field(90, ge=0, le=3600)
    stream_cache_min_free_gib: float = Field(10, ge=0, le=100_000)
    stream_cache_idle_ttl_seconds: int = Field(1800, ge=60, le=30 * 86400)
    # Débit maximal vers un lecteur servi par le cache, en Mbit/s ; 0 : sans limite.
    stream_cache_max_mbps: float = Field(0, ge=0, le=100_000)

    mediaflow_url: str = ""
    mediaflow_api_password: str = ""

    @field_validator("ddl_search_language")
    @classmethod
    def _search_language(cls, value: str) -> str:
        return normalize_language(value) if value.strip() else DEFAULT_SEARCH_LANGUAGE

    @field_validator("tmdb_language")
    @classmethod
    def _tmdb_language(cls, value: str) -> str:
        return normalize_language(value) if value.strip() else ""

    _csv_fields = field_validator(
        "rdt_supported_hosters", "rdt_categories", "flaresolverr_allowed_hosts", mode="before"
    )(_csv)

    @field_validator(
        "internal_url",
        "public_url",
        "release_base_url",
        "rdt_base_url",
        "alldebrid_api_url",
        "realdebrid_api_url",
        "torbox_api_url",
        "debridlink_api_url",
    )
    @classmethod
    def _check_url(cls, value: str) -> str:
        if not value:
            return value
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("URL http(s) absolue attendue")
        if parts.query or parts.fragment or parts.username:
            raise ValueError("URL sans identifiants ni paramètres attendue")
        return value.rstrip("/")

    @field_validator("flaresolverr_proxy_host")
    @classmethod
    def _proxy_host(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"[A-Za-z0-9._-]{1,253}|[0-9a-fA-F:]{2,45}", value):
            raise ValueError("nom d'hôte ou adresse attendu, sans schéma ni port")
        return value

    @property
    def profiles_target(self) -> Path:
        """Là où la console écrit."""
        return (self.profiles_dir or self.config_dir) / "profiles.yaml"

    @property
    def release_base(self) -> str:
        return self.release_base_url or self.internal_url

    @property
    def path_prefix(self) -> str:
        return urlsplit(self.public_url).path.rstrip("/")

    @property
    def grab_supported(self) -> bool:
        return self.rdt_debrid_provider.lower() in DEBRID_WITH_DDL


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = dict(os.environ if env is None else env)
    values: dict[str, str] = {}
    for name in Settings.model_fields:
        key = name.upper()
        if key == "CINEMETA_ENABLED":
            key = "METADATA_CINEMETA_ENABLED"
        raw = env.get(key, "")
        if key in SECRET_NAMES and not raw and env.get(f"{key}_FILE"):
            path = Path(env[f"{key}_FILE"])
            # La clé du Stream est facultative : absente, l'intégration le dit
            # et le reste du service démarre.
            optional = ("STREAM_ALLDEBRID_API_KEY", "DEBRID_INSPECTION_ALLDEBRID_API_KEY")
            if key not in optional or path.is_file():
                raw = path.read_text(encoding="utf-8").strip()
        if raw != "":
            values[name] = raw
    return Settings.model_validate(values)
