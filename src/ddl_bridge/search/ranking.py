"""Classement configurable et déterministe.

Principe de ``core/ranking.py`` de Ranger (MIT) : une liste de critères appliqués
dans l'ordre, réécrite ici sur les releases du bridge. Sans préférence dans le
profil, l'ordre historique est conservé ; il départage toujours les égalités.
"""

from __future__ import annotations

from ddl_bridge.parsing.release import RESOLUTION_ORDER, SOURCE_ORDER
from ddl_bridge.parsing.traits import Traits, traits
from ddl_bridge.profiles import UNKNOWN, Profile
from ddl_bridge.sdk import Release
from ddl_bridge.search.equivalence import equivalent

# Ordres appliqués quand un critère est demandé sans liste de préférence.
_DEFAULT_ORDERS: dict[str, tuple[str, ...]] = {
    "language": ("VFF", "TRUEFRENCH", "VFI", "VF", "FRENCH", "VFQ", "MULTI", "VOSTFR", "VO"),
    "resolution": ("2160p", "1080p", "720p", "480p"),
    "source": tuple(SOURCE_ORDER),
    "video_codec": ("x265", "AV1", "x264", "XviD"),
    "audio_codec": ("TrueHD", "DTS-X", "DTS-HD", "FLAC", "LPCM", "EAC3", "DTS", "AC3", "AAC"),
    "hdr": ("DV", "HDR10+", "HDR10", "HDR", "HLG", "SDR"),
}
_RESOLUTION_SCORE = {"2160p": 4000, "1080p": 3000, "720p": 2000, "480p": 1000}
_SOURCE_SCORE = {
    "REMUX": 500,
    "BluRay": 400,
    "WEB-DL": 350,
    "HDLight": 300,
    "BDRip": 280,
    "BRRip": 260,
    "WEBRip": 250,
    "HDRip": 180,
    "HDTV": 120,
    "DVDRip": 100,
    "TVRip": 80,
    "HDCAM": -2000,
}


def criteria(profile: Profile) -> tuple[str, ...]:
    """Ceux du profil ; à défaut, ceux dont il donne un ordre de préférence."""
    if profile.sort:
        return profile.sort
    declared = (
        ("language", profile.language_order),
        ("resolution", profile.resolution_order),
        ("source", profile.source_order),
        ("video_codec", profile.video_codec_order),
        ("audio_codec", profile.audio_codec_order),
        ("hdr", profile.hdr_order),
        ("provider", profile.provider_priority),
    )
    return tuple(name for name, order in declared if order)


def _values(criterion: str, found: Traits) -> tuple[str, ...]:
    single = {
        "resolution": found.resolution,
        "source": found.source,
        "video_codec": found.video_codec,
    }
    if criterion in single:
        value = single[criterion]
        return (value,) if value else ()
    return {"language": found.languages, "audio_codec": found.audio, "hdr": found.hdr}[criterion]


def _position(values: tuple[str, ...], order: tuple[str, ...]) -> int:
    """Rang de la meilleure valeur. Non listée : après la liste ; inconnue : en
    dernier, sauf si l'ordre place « unknown » ailleurs."""
    if not values:
        return order.index(UNKNOWN) if UNKNOWN in order else len(order) + 1
    return min(order.index(v) if v in order else len(order) for v in values)


def score(release: Release, profile: Profile) -> int:
    """Note de qualité d'ensemble ; plus haute, meilleure."""
    found = traits(release)
    total = _RESOLUTION_SCORE.get(found.resolution or "", 500)
    total += _SOURCE_SCORE.get(found.source or "", 150)
    total += 120 if "DV" in found.hdr else 0
    total += 80 if any(f.startswith("HDR") for f in found.hdr) else 0
    total += 30 if found.bit_depth and found.bit_depth >= 10 else 0
    total += {"x265": 40, "AV1": 50}.get(found.video_codec or "", 0)
    order = profile.language_order or _DEFAULT_ORDERS["language"]
    total += max(0, len(order) - _position(found.languages, order)) * 25
    if found.low_quality:
        total -= 2000
    return total


def _rank(criterion: str, profile: Profile, release: Release) -> int:
    if criterion == "size_desc":
        return -(release.size or 0)
    if criterion == "size_asc":
        return release.size or (1 << 62)  # taille inconnue en dernier
    if criterion == "score":
        return -score(release, profile)
    if criterion == "provider":
        order = profile.provider_priority
        return order.index(release.provider) if release.provider in order else len(order)
    order = getattr(profile, _ORDER_FIELDS[criterion]) or _DEFAULT_ORDERS[criterion]
    return _position(_values(criterion, traits(release)), order)


_ORDER_FIELDS = {
    "language": "language_order",
    "resolution": "resolution_order",
    "source": "source_order",
    "video_codec": "video_codec_order",
    "audio_codec": "audio_codec_order",
    "hdr": "hdr_order",
}


def preference(profile: Profile, release: Release) -> tuple[int, ...]:
    return tuple(_rank(criterion, profile, release) for criterion in criteria(profile))


def explain(profile: Profile, release: Release) -> list[dict]:
    """Pourquoi une release est classée là : critère, valeur lue et rang."""
    found = traits(release)
    lines = []
    for criterion in criteria(profile):
        if criterion.startswith("size"):
            value: object = release.size
        elif criterion == "score":
            value = score(release, profile)
        elif criterion == "provider":
            value = release.provider
        else:
            value = list(_values(criterion, found))
        lines.append(
            {"criterion": criterion, "value": value, "rank": _rank(criterion, profile, release)}
        )
    return lines


def default_order(release: Release) -> tuple:
    """L'ordre historique du bridge."""
    return (
        RESOLUTION_ORDER.get(release.resolution, 4),
        SOURCE_ORDER.get(release.source or "", 99),
        -(release.size or 0),
    )


class Quota:
    """Les places qu'accorde un profil (``max_results``, ``max_per_resolution``).

    Seules les versions retenues en prennent une : une version indisponible
    laisse la sienne à la suivante. ``per_episode`` compte chaque épisode (ou
    pack) à part, pour qu'une recherche de saison ne perde pas d'épisodes.
    """

    def __init__(
        self, profile: Profile, *, per_episode: bool = False, select_equivalent: bool = False
    ) -> None:
        self.total = profile.max_results
        self.per_resolution = profile.max_per_resolution
        self.per_episode = per_episode
        self.equivalent_editions = select_equivalent and profile.equivalent_editions
        self.chosen: dict[str, Release] = {}
        self.taken: dict[str, dict[str, int]] = {}  # lot → résolution → places prises

    @property
    def limited(self) -> bool:
        return bool(self.total or self.per_resolution)

    def _slot(self, group) -> tuple[str, str]:
        release = group.primary.release
        lot = f"{release.season}:{list(release.episodes)}" if self.per_episode else ""
        return lot, release.resolution or ""

    def alternate_selected(self, group) -> bool:
        return self.equivalent_editions and any(
            equivalent(edition, group.primary.release) for edition in self.chosen.values()
        )

    def full(self, group) -> bool:
        if self.alternate_selected(group):
            return True
        lot, resolution = self._slot(group)
        taken = self.taken.get(lot, {})
        if self.total and sum(taken.values()) >= self.total:
            return True
        return bool(self.per_resolution) and taken.get(resolution, 0) >= self.per_resolution

    def take(self, group) -> None:
        if self.equivalent_editions:
            self.chosen[group.primary.id] = group.primary.release
        lot, resolution = self._slot(group)
        taken = self.taken.setdefault(lot, {})
        taken[resolution] = taken.get(resolution, 0) + 1

    def within(self, groups: list) -> list:
        """Ceux qui tiendraient dans les places restantes s'ils étaient tous
        retenus : la liste limitée, ou un majorant de ce qui reste à trouver.
        """
        if not self.limited:
            return [g for g in groups if not self.alternate_selected(g)]
        # Majorant : une édition non vérifiée ne peut pas masquer ses alternatives.
        trial = self.copy()
        kept = []
        for group in groups:
            if not trial.full(group):
                trial.take(group)
                trial.chosen = dict(self.chosen)
                kept.append(group)
        return kept

    def copy(self) -> Quota:
        other = Quota.__new__(Quota)
        other.total, other.per_resolution = self.total, self.per_resolution
        other.per_episode = self.per_episode
        other.equivalent_editions = self.equivalent_editions
        other.chosen = dict(self.chosen)
        other.taken = {lot: dict(counts) for lot, counts in self.taken.items()}
        return other

    def restore(self, taken: object) -> bool:
        """Reprend les places d'une page précédente ; faux si le contenu est illisible."""
        if not isinstance(taken, dict) or not all(
            isinstance(counts, dict) and all(isinstance(n, int) for n in counts.values())
            for counts in taken.values()
        ):
            return False
        self.taken = {lot: dict(counts) for lot, counts in taken.items()}
        return True
