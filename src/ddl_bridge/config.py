"""Réglages lus dans l'environnement. Tout secret accepte la forme ``_FILE``."""

from __future__ import annotations

import os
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
)
# Réglages du transport média retiré : ignorés, et signalés au démarrage.
OBSOLETE_PREFIXES = ("STREAM_CACHE_", "MEDIAFLOW_")
# Ancien service de rendu : seul FLARESOLVERR_ENABLED est encore lu, à défaut de
# SOLVER_ENABLED. Les autres sont ignorés, et signalés au démarrage.
LEGACY_SOLVER_PREFIX = "FLARESOLVERR_"
LEGACY_SOLVER_ENABLED = "FLARESOLVERR_ENABLED"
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
    max_qualify: int = 20  # vérifications neuves par fournisseur, en plus de la page
    qualify_budget_seconds: float = Field(15.0, gt=0, le=80)
    domain_concurrency: int = 2

    tmdb_api_key: str = ""
    tmdb_url: str = "https://api.themoviedb.org/3"
    cinemeta_enabled: bool = True
    cinemeta_url: str = "https://v3-cinemeta.strem.io"
    # Titres sans clé (SPARQL, identifiant exact seulement).
    wikidata_enabled: bool = True
    wikidata_url: str = "https://query.wikidata.org/sparql"
    # La politique de Wikimedia demande un agent descriptif ; y mettre son contact.
    wikidata_user_agent: str = ""
    metadata_budget_seconds: float = Field(8.0, gt=0, le=30)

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

    # Service solver (turnsolver) : rendu, liens protégés, jetons. Sans « /v1 ».
    solver_enabled: bool = False
    solver_url: str = "http://turnsolver:8191"
    solver_timeout_ms: int = Field(60000, ge=1, le=180000)  # un rendu
    # Repli si turnsolver ne signale pas ``max_browsers``.
    solver_max_concurrency: int = Field(2, ge=1, le=16)

    # Stream : hébergeurs débloqués à la lecture, avec une clé AllDebrid propre
    # au bridge. Jamais celle de RDT Client, et rien n'est envoyé à RDT.
    stream_alldebrid_enabled: bool = False
    stream_alldebrid_api_key: str = ""
    # Préqualification des fichiers (SDK 1.2) : une clé distincte, pour les seules
    # instances de providers.yaml qui l'autorisent. Rien n'est débloqué.
    debrid_inspection_enabled: bool = False
    debrid_inspection_alldebrid_api_key: str = ""
    # Déclaration de l'administrateur : cette clé est celle du compte AllDebrid
    # qu'utilise RDT. Utile seulement si RDT ne permet pas de le constater.
    debrid_inspection_same_account_as_rdt: bool = False
    debrid_inspection_max_per_search: int = Field(64, ge=4, le=1000)
    debrid_inspection_cache_seconds: int = Field(900, ge=60, le=3600)
    # Noms des réglages retirés présents dans l'environnement (jamais leurs valeurs).
    obsolete_settings: tuple[str, ...] = ()
    legacy_solver_settings: tuple[str, ...] = ()  # FLARESOLVERR_* ignorés
    legacy_solver_enabled: bool = False  # FLARESOLVERR_ENABLED lu à la place de SOLVER_ENABLED

    @field_validator("ddl_search_language")
    @classmethod
    def _search_language(cls, value: str) -> str:
        return normalize_language(value) if value.strip() else DEFAULT_SEARCH_LANGUAGE

    @field_validator("tmdb_language")
    @classmethod
    def _tmdb_language(cls, value: str) -> str:
        return normalize_language(value) if value.strip() else ""

    _csv_fields = field_validator("rdt_supported_hosters", "rdt_categories", mode="before")(_csv)

    @field_validator(
        "internal_url",
        "public_url",
        "release_base_url",
        "rdt_base_url",
        "alldebrid_api_url",
        "realdebrid_api_url",
        "torbox_api_url",
        "debridlink_api_url",
        "solver_url",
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
    values: dict[str, object] = {}
    obsolete = sorted(k for k, v in env.items() if k.startswith(OBSOLETE_PREFIXES) and v)
    if obsolete:
        values["obsolete_settings"] = tuple(obsolete)
    legacy = {k for k, v in env.items() if k.startswith(LEGACY_SOLVER_PREFIX) and v}
    if LEGACY_SOLVER_ENABLED in legacy and not env.get("SOLVER_ENABLED"):
        values["solver_enabled"] = env[LEGACY_SOLVER_ENABLED]
        values["legacy_solver_enabled"] = True
        legacy.discard(LEGACY_SOLVER_ENABLED)
    if legacy:
        values["legacy_solver_settings"] = tuple(sorted(legacy))
    for name in Settings.model_fields:
        if name in ("obsolete_settings", "legacy_solver_settings", "legacy_solver_enabled"):
            continue
        key = name.upper()
        if key in ("CINEMETA_ENABLED", "WIKIDATA_ENABLED"):
            key = f"METADATA_{key}"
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
