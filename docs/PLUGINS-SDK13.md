# Guide pour les agents des plugins — SDK 1.3 (0.9.0)

Un plugin n'importe que `ddl_bridge.sdk`. Les exemples Python de cette page sont
exécutés par la suite de tests (`tests/test_sdk_surface.py`).

## Ce qui change, et ce qui ne change pas

- Les plugins **1.0, 1.1 et 1.2 fonctionnent sans modification** ; aucun export
  n'a disparu, aucune identité d'édition ni GUID ne change.
- Déclarer `sdk_version: "1.3"` seulement si le plugin importe les fonctions
  ci-dessous : un noyau plus ancien le refusera proprement au lieu d'échouer à
  l'import.
- `Media.localized` peut désormais contenir une langue sans région (`"fr"`,
  source Wikidata) ; `Media.localized_title("fr-FR")` la rend si aucune
  variante `fr-FR` n'existe. Ne pas lire `localized[...]` directement.

## Fonctions communes

| Fonction | Signature | Rend |
|---|---|---|
| `release_from_name` | `(ref: str, name: str, **explicit) -> Release` | les champs explicites non vides priment ; `size` en octets ou « 4,2 Go » ; lève `pydantic.ValidationError` pour un type impossible |
| `parse_release` | `(name: str) -> ParsedRelease` | titre, année, saison, épisodes, langues, résolution, source, codecs, HDR, groupe, détails |
| `parse_episode` | `(text: str) -> tuple[int \| None, tuple[int, ...], int \| None]` | saison, épisodes, position ; saison sans épisode = pack |
| `canonical_value` | `(kind: str, text: str) -> str \| None` | forme de référence d'un mot seul ; `kind` : `resolution`, `source`, `video_codec`, `audio_codec`, `hdr`, `language` |
| `metadata_languages` | `(name: str, audio: str \| None = None) -> tuple[str, ...]` | langues déclarées, sans déduire VF de MULTI |
| `has_french_audio` | `(languages: tuple[str, ...]) -> bool` | |
| `normalize_title` | `(text: str \| None) -> str` | mots sans accents ni ponctuation |
| `title_key` | `(text: str \| None) -> str` | clé d'égalité de deux titres (ce que le noyau compare) |
| `dotted` | `(text: str) -> str` | `Titre.Sans.Accents` |
| `parse_size` | `(value: str \| int \| float \| None) -> int \| None` | octets, `None` si inconnu (jamais 0) |

```python
from ddl_bridge.sdk import parse_episode, parse_release, parse_size, release_from_name

release = release_from_name(
    "fiche-42:1080p",  # identifiant stable chez la source, jamais une adresse
    "Le.Film.2020.MULTI.VFF.1080p.WEB-DL.x265-GRP",
    size="4,2 Go",
    imdb_id="tt0000042",  # ce que la source dit explicitement prime
)
assert (release.title, release.year, release.resolution) == ("Le Film", 2020, "1080p")
assert release.languages == ("VFF", "MULTI") and release.size == int(4.2 * 1024**3)
assert parse_release("Serie - Saison 3 - VF").season == 3
assert parse_episode("Serie.S02E05")[:2] == (2, (5,))
assert parse_size("inconnue") is None
```

## Titres : ne pas décider à la place du noyau

Le noyau vérifie chaque release : identifiants IMDb/TMDB (éliminatoires), sinon
titre (`title_key` égal à un titre connu, traductions et alias compris), année
pour un film, saison et épisode. **Aucune ressemblance** (Levenshtein, titre
contenu) n'est acceptée : un plugin qui élargit son filtre ne fait que
multiplier les requêtes. Pour écarter tôt les pages d'un site :

```python
from ddl_bridge.sdk import title_key

wanted = {title_key(t) for t in ("Spider-Man", "L'Homme-araignée")}
assert title_key("Spiderman") in wanted
assert title_key("Spider-Man 2") not in wanted
```

## Titres à chercher et année

`query.search_title` (capacité `search_titles`) donne le titre à chercher ; le
noyau gère les replis, au plus quatre, et s'arrête au premier refus. Ne pas
boucler sur `titles_by_preference()` dans le plugin. L'année attendue est dans
`query.media.year` ; elle peut être inconnue.

## Liens derrière un débrideur

À préférer : la voie **déclarative**. `get_links` rend
`Candidate(url=…, kind="redirector")` ; le noyau contrôle la destination, lit la
page par l'API officielle du débrideur, retient le fichier de l'édition et le
remet au bon parcours (Download ou Stream). Le plugin ne lit aucune clé, ne
choisit aucun compte et ne contacte aucun service interne.

```python
from ddl_bridge.sdk import Candidate

Candidate(url="https://exemple.invalid/page/42", kind="redirector")
Candidate(url="https://exemple.invalid/f/1", package="1080p", part=1, parts_total=2)
```

Pour écarter avant publication (préqualification, capacité
`debrid_inspection`), voir
[`examples/providers/example_debrid`](../examples/providers/example_debrid) et
[CONTRAT-PLUGINS-DEBRID.md](CONTRAT-PLUGINS-DEBRID.md). Ne pas prêter à
Real-Debrid les fonctions d'AllDebrid.

## Erreurs : jamais une liste vide à la place d'un échec

```python
from ddl_bridge.sdk import (
    InteractionRequired,
    InteractionSignal,
    OperationSignal,
    ProviderOperationError,
    SearchOutcome,
)

# Vérification restante : la signaler. Seul context.solver (SDK 2.0) en traite.
InteractionRequired(InteractionSignal(stage="search", reason="human_verification"))
# Refus ou panne : le noyau respecte Retry-After et ne mémorise pas un « vide ».
ProviderOperationError(OperationSignal(stage="links", reason="rate_limited", retry_after=60))
# Résultats déjà collectés avant de manquer de temps.
SearchOutcome(status="partial", releases=[])
```

## Délais et parallélisme

- `timeout_seconds` (manifeste, puis instance ; 60 au plus) borne **une** source.
- `SEARCH_BUDGET_SECONDS` (8 par défaut) est l'échéance commune d'une recherche :
  une source ne dispose réellement de 60 s que si ce budget le permet.
- Les sources sont interrogées en parallèle ; l'exception d'une source ne touche
  qu'elle. À l'échéance, le travail restant est annulé : ne pas avaler
  `asyncio.CancelledError`.
- Les appels identiques simultanés sont partagés par le noyau : pas de cache ni
  de verrou dans le plugin.
- Chaque requête passe par `self.http` (quotas, pauses, destinations).

## Migrer une implémentation locale

| Code local (style DDLArr) | Remplacement |
|---|---|
| `parseQuality` | `parse_release(name).resolution` / `.source` |
| `parseLanguage` | `parse_release(name).languages`, `has_french_audio` |
| `parseSeasonEpisode` | `parse_episode` |
| `parseSize` | `parse_size` |
| `normalizeForMatch`, retrait des crochets | `title_key` |
| distance de Levenshtein, « titre contenu » | rien : le noyau décide |
| GUID calculé sur l'adresse | `ref` stable ; le noyau calcule l'identité |
| recherche IMDb → titre (TMDB, Wikidata) | `query.media`, déjà rempli |
| résolution de pages, débridage | `Candidate`, `context.debrid` |

Pour essayer un plugin sans service réel, partir de
`tests/test_ddlarr_cases.py` (données synthétiques).
