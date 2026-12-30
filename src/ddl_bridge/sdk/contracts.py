"""Contrats typés échangés entre le moteur et les fournisseurs."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ddl_bridge.parsing.text import clean_url, normalize_title
from ddl_bridge.sdk.rendering import RenderFailure


class MediaType(StrEnum):
    MOVIE = "movie"
    SERIES = "series"


def _title_key(value: str) -> str:
    return normalize_title(value) or value.casefold()


class Media(BaseModel):
    """Œuvre recherchée. ``titles`` contient les titres alternatifs connus."""

    model_config = ConfigDict(frozen=True)

    type: MediaType
    imdb_id: str | None = None
    tmdb_id: int | None = None
    title: str | None = None  # titre original ou canonique
    titles: tuple[str, ...] = ()
    year: int | None = None
    # SDK 1.1 : ce qu'on sait de chaque titre ; vide quand la source de
    # métadonnées ne le dit pas.
    original_title: str | None = None
    original_language: str | None = None  # « en », « fr »
    english_title: str | None = None
    localized: dict[str, str] = Field(default_factory=dict)  # « fr-FR » ou « fr » → titre
    provenance: str = ""  # « tmdb », « wikidata+cinemeta »…, vide : la requête seule

    def localized_title(self, language: str | None) -> str | None:
        """Le titre de cette langue et région, sinon celui de la langue sans
        région (SDK 1.3, Wikidata). Jamais celui d'une autre région."""
        if not language:
            return None
        return self.localized.get(language) or self.localized.get(language.split("-")[0])

    def titles_by_preference(self, language: str | None = None) -> tuple[str, ...]:
        """Ordre de recherche : langue demandée, original, anglais, titre
        canonique, même langue d'une autre région, puis les autres alias.
        Sans répétition à la casse et à la ponctuation près.
        """
        prefix = f"{language.split('-')[0]}-" if language else None
        ordered = (
            self.localized_title(language),
            self.original_title,
            self.english_title,
            self.title,
            *(t for tag, t in sorted(self.localized.items()) if prefix and tag.startswith(prefix)),
            *self.titles,
        )
        kept: dict[str, str] = {}
        for value in ordered:
            if value:
                kept.setdefault(_title_key(value), value)
        return tuple(kept.values())

    def all_titles(self) -> tuple[str, ...]:
        seen: list[str] = []
        for value in (self.title, *self.titles):
            if value and value not in seen:
                seen.append(value)
        return tuple(seen)


class SearchQuery(BaseModel):
    model_config = ConfigDict(frozen=True)

    media: Media | None = None  # None : texte libre sans type connu
    media_type: MediaType | None = None
    text: str | None = None
    season: int | None = None  # 0 = épisodes spéciaux
    episode: int | None = None
    # SDK 1.1. ``language`` : la langue de recherche effective du fournisseur.
    # ``search_title`` : le titre à chercher maintenant, fourni aux sources qui
    # déclarent la capacité ``search_titles`` (le bridge gère les replis).
    language: str | None = None
    search_title: str | None = None

    def titles_by_preference(self) -> tuple[str, ...]:
        if self.media is None:
            return (self.text,) if self.text else ()
        return self.media.titles_by_preference(self.language)


class Release(BaseModel):
    """Une édition précise publiée par un fournisseur.

    ``ref`` est la clé stable de l'édition chez le fournisseur (page et
    variante). Deux qualités ou deux épisodes d'une même page doivent avoir des
    ``ref`` différents ou des champs d'édition différents.
    """

    provider: str = ""  # renseigné par le moteur
    ref: str
    name: str  # nom de release tel que publié
    title: str  # titre de l'œuvre tel que publié
    aliases: tuple[str, ...] = ()  # autres titres connus de la source (original, traduit)
    type: MediaType
    year: int | None = None
    imdb_id: str | None = None
    tmdb_id: int | None = None
    # Provenance fixée par le moteur avant enrichissement de la requête.
    imdb_from_source: bool = False
    tmdb_from_source: bool = False
    season: int | None = None
    episodes: tuple[int, ...] = ()  # vide avec une saison : pack
    languages: tuple[str, ...] = ()  # VFF, VFQ, VFI, VF, TRUEFRENCH, FRENCH, MULTI, VOSTFR, VO
    resolution: str | None = None  # 2160p, 1080p, 720p, 480p
    source: str | None = None  # WEB-DL, BluRay, REMUX...
    video_codec: str | None = None
    audio_codec: str | None = None
    hdr: str | None = None  # DV, HDR10+, HDR10, HDR
    group: str | None = None
    # Détails facultatifs (SDK 1.x) : absents, ils sont lus dans ``name``. Ils ne
    # font pas partie de l'identité d'une édition.
    hdr_formats: tuple[str, ...] = ()  # DV, HDR10+, HDR10, HDR, HLG, SDR
    audio_formats: tuple[str, ...] = ()  # TrueHD, DTS-HD, EAC3…
    audio_channels: str | None = None  # « 5.1 »
    subtitles: tuple[str, ...] = ()  # FR, EN, MULTI
    size: int | None = None  # octets ; None si inconnu
    published_at: datetime | None = None
    page_url: str | None = None  # page d'origine (provenance)
    data: dict[str, Any] = Field(default_factory=dict)  # privé au fournisseur


class OperationSignal(BaseModel):
    """Typed non-interactive failure; never put service bodies or secrets here."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    stage: Literal["search", "login", "details", "links", "resolve"]
    reason: Literal[
        "validation_failed",
        "forbidden",
        "unauthorized",
        "rate_limited",
        "invalid_json",
        "http_error",
        "render_failed",
        "network",
        "timeout",
    ]
    http_status: int | None = Field(default=None, ge=100, le=599)
    retry_after: float | None = Field(default=None, ge=0, le=86400)
    render_failure: RenderFailure | None = None


class InteractionSignal(BaseModel):
    """Signal explicite du service, sans URL, jeton ni cookie.
    Un signal n'est pas une preuve de résolution ni une autorisation de rejouer.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    stage: Literal["search", "login", "details", "links", "resolve"]
    reason: Literal["human_verification", "session_expired", "authentication_required"]
    http_status: int | None = Field(default=None, ge=100, le=599)
    expires_at: float | None = None


class InteractionResume(BaseModel):
    """Demande corrélée, pas une preuve d'authentification ni un jeton de challenge."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str
    signal: InteractionSignal


class SearchOutcome(BaseModel):
    """Bilan facultatif d'une recherche de métadonnées (SDK 1.x).

    Une source peut rendre ses métadonnées déjà collectées avec `partial`
    avant son propre délai. `verification_required` n'autorise aucune édition
    à être publiée. Les liens restent soumis aux contrôles du moteur.
    """

    status: Literal["complete", "partial", "verification_required"] = "complete"
    releases: list[Release] = Field(default_factory=list)
    interaction: InteractionSignal | None = None


class Candidate(BaseModel):
    """Un lien possible pour une release.

    ``package`` regroupe les liens d'un même conditionnement (même hébergeur,
    même découpage). Un conditionnement multipartie doit être complet.
    """

    url: str
    package: str = ""
    filename: str | None = None
    part: int | None = None
    parts_total: int | None = None
    size: int | None = None
    # Nécessaires à la lecture. Jamais journalisés ; le Stream ne les remet au
    # lecteur que s'ils sont tous sans secret, sinon la source n'est pas proposée.
    headers: dict[str, str] = Field(default_factory=dict)
    needs_render: bool = False
    expires_at: float | None = None  # epoch
    # SDK 1.2 : « redirector » désigne une page intermédiaire que seul le noyau
    # peut lire, par l'API officielle du débrideur, si l'administrateur l'autorise.
    # Elle n'est jamais suivie, rendue ni prise pour un lien d'hébergeur.
    kind: Literal["standard", "redirector"] = "standard"

    @field_validator("url")
    @classmethod
    def _one_url(cls, url: str) -> str:
        if not clean_url(url):
            raise ValueError("URL illisible")
        return url


def valid_candidates(items: list) -> tuple[list[Candidate], int]:
    """Les liens exploitables et le nombre d'écartés : un seul lien illisible ne
    doit pas emporter les autres."""
    found: list[Candidate] = []
    refused = 0
    for item in items:
        try:
            found.append(Candidate.model_validate(item))
        except ValueError:
            refused += 1
    return found, refused


class ResolutionState(StrEnum):
    PLAYABLE_HTTP = "playable_http"
    PLAYABLE_HLS = "playable_hls"
    HOSTER_LINK = "hoster_link"
    EXTERNAL = "external"
    AUTH_REQUIRED = "auth_required"
    INTERACTION_REQUIRED = "interaction_required"
    PREMIUM_REQUIRED = "premium_required"
    EXPIRED = "expired"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


PLAYABLE_STATES = frozenset({ResolutionState.PLAYABLE_HTTP, ResolutionState.PLAYABLE_HLS})


class Resolution(BaseModel):
    state: ResolutionState
    url: str | None = None  # destination finale
    content_type: str | None = None
    size: int | None = None
    expires_at: float | None = None
    detail: str = ""  # diagnostic sans URL ni secret
    needs_headers: bool = False
    # Les en-têtes que la destination exige, s'ils sont connus. En mémoire
    # seulement : jamais sérialisés, donc ni écrits ni exportés.
    headers: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    interaction: InteractionSignal | None = None
    operation: OperationSignal | None = None
    # Posés par le noyau seul pour un lien virtuel d'un débrideur : son nom, le
    # domaine de l'hébergeur réel et le fichier qu'il désigne.
    via: str = ""
    host: str = ""
    filename: str = ""


class LinkDelivery(BaseModel):
    """Liens d'hébergeur à remettre à RDT pour une édition."""

    release_id: str
    post_url: str
    links: tuple[str, ...]
