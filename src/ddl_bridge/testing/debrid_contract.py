"""Essais de contrat SDK 1.2, réutilisables par un projet de plugin.

Aucun réseau, aucune clé, aucun noyau : un faux ``context.debrid`` répond ce
qu'on lui demande. Depuis le dépôt du plugin ::

    from ddl_bridge.testing.debrid_contract import check_provider

    violations = await check_provider(provider, SearchQuery(text="Mon titre"))
    assert not violations, violations

Le fournisseur doit être construit avec ses vraies données d'essai (synthétiques)
et un ``ProviderContext`` ordinaire.
"""

from __future__ import annotations

import hashlib
import time
from typing import get_args

from ddl_bridge.sdk import (
    Candidate,
    DebridSource,
    Inspection,
    InspectionFile,
    InspectionIntent,
    InspectionState,
    Provider,
    Release,
    SearchOutcome,
    SearchQuery,
)

# Constats qui peuvent changer d'eux-mêmes : la release ne doit pas disparaître.
UNCERTAIN: tuple[InspectionState, ...] = (
    "disabled",
    "unavailable",
    "authentication_required",
    "human_verification",
    "rate_limited",
    "timeout",
    "invalid_response",
    "expired",
    "budget_exhausted",
)


def inspection(state: InspectionState, *filenames: str, size: int = 3_000_000_000) -> Inspection:
    """Un constat tel que le noyau le rendrait."""
    if state != "ready":
        return Inspection(state=state, retry_after=30.0 if state == "rate_limited" else None)
    files = tuple(
        InspectionFile(
            opaque_id=hashlib.sha256(name.encode()).hexdigest()[:32],
            filename=name,
            size=size,
            available=True,
        )
        for name in filenames or ("Film.Exemple.2025.FRENCH.1080p.WEB.x264-GRP.mkv",)
    )
    return Inspection(state="ready", files=files, expires_at=int(time.time()) + 900)


def example_inspections() -> dict[str, Inspection]:
    """Un exemple par état, à sérialiser avec ``model_dump_json()``."""
    return {state: inspection(state) for state in get_args(InspectionState)}


class ScriptedInspector:
    """``context.debrid`` factice : le constat par adresse, sinon ``default``.
    ``sources`` garde ce qui a été demandé."""

    def __init__(
        self,
        answers: dict[str, Inspection] | None = None,
        default: Inspection | None = None,
    ) -> None:
        self.answers = answers or {}
        self.default = default or inspection("not_found")
        self.sources: list[DebridSource] = []
        self.intents: list[str] = []

    async def inspect(self, source: DebridSource, *, intent: InspectionIntent) -> Inspection:
        self.sources.append(source)
        self.intents.append(intent)
        return self.answers.get(source.url, self.default)


async def _search(provider: Provider, query: SearchQuery) -> list[Release]:
    found = await provider.search(query)
    return found.releases if isinstance(found, SearchOutcome) else found


def _refs(releases: list[Release]) -> set[str]:
    return {release.ref for release in releases}


async def check_provider(provider: Provider, query: SearchQuery) -> list[str]:
    """Ce que le noyau attend d'un plugin, avec ou sans préqualification.

    ``query`` doit trouver au moins une release dans les données d'essai.
    Rend la liste des manquements ; vide : le contrat est tenu."""
    found: list[str] = []
    original = provider.context.debrid
    try:
        provider.context.debrid = None  # noyau 1.1, ou instance non autorisée
        releases = await _search(provider, query)
        if not releases:
            return ["search sans context.debrid : aucune release"]

        links: dict[str, list[Candidate]] = {}
        for release in releases:
            links[release.ref] = await provider.get_links(release)
            if not links[release.ref]:
                found.append(f"get_links : aucun candidat pour {release.name}")
        public = " ".join(r.model_dump_json() for r in releases)
        for candidates in links.values():
            for candidate in candidates:
                if candidate.url in public:
                    found.append("une adresse de candidat figure dans les données de la release")
                if candidate.kind == "redirector":
                    try:
                        DebridSource(
                            release_ref="ref",
                            origin_ref="miroir",
                            kind="redirector",
                            url=candidate.url,
                        )
                    except ValueError:
                        found.append("une page intermédiaire n'est pas en https propre")

        for state in UNCERTAIN:
            inspector = ScriptedInspector(default=inspection(state))
            provider.context.debrid = inspector
            seen = await _search(provider, query)
            if _refs(seen) != _refs(releases):
                found.append(f"constat « {state} » : une release a été retirée")
            if "grab" in inspector.intents:
                found.append("search consulte avec l'intention « grab »")
    finally:
        provider.context.debrid = original
    return list(dict.fromkeys(found))
