# Diagnostics de recherche et qualification

Le moteur conserve un seul index SQLite et ne télécharge aucun média. Les deux
sorties utilisent toujours les contrôles de qualification existants, sans
exception pour les destinations protégées ni modification des politiques réseau.

## Contrat fournisseur

Le SDK 1.x accepte toujours `search(query) -> list[Release]`. Le nouveau type
facultatif `SearchOutcome` permet à une source autorisée de distinguer :

- `complete` : recherche de métadonnées terminée, éventuellement vide ;
- `partial` : métadonnées déjà collectées, avant le délai propre au fournisseur ;
- `verification_required` : accès nécessitant une intervention autorisée. Aucune
  édition de cette réponse n'entre dans l'index, même si le plugin en fournit.

Le délai global reste une limite dure. Un fournisseur historique qui ne retourne
aucun résultat avant son expiration ne peut pas restituer ses résultats internes.
Les résultats terminés des autres fournisseurs restent disponibles. Les plugins
existants ne sont pas modifiés et n'utilisent pas automatiquement ce contrat.

Le cache des recherches conserve les rapports et leur état partiel avec le TTL
court déjà configuré. La migration 0005 ajoute la colonne `reports`, invalide
uniquement le cache de recherche et préserve index, résolutions, identités,
secrets et tâches RDT. Les verdicts de qualification conservent leur cache et
leurs expirations indépendantes.

## Observation

`GET /diagnostics.json` (clé administrateur) expose la version du manifeste
chargé par le processus, `last_search.status` (`ok`, `empty`, `filtered`,
`timeout`, `partial`, `verification_required`, `error`), les compteurs habituels,
`last_search.cached` et `last_qualification` par sortie. Le champ historique `providers[].last_search` conserve le dernier
rapport
par fournisseur et peut être remplacé par une autre requête. En revanche,
`last_qualification.newznab` et `last_qualification.stremio` conservent
chacun un instantané de leur dernière requête terminée, avec `request_id`,
type de média, saison et épisode, cache, état partiel et `provider_reports`.
Comparer cet identifiant à l'en-tête `X-DDL-Request-ID` de la réponse.
Aucun titre, lien ou jeton n'est inclus dans ces instantanés.

`providers[].resolutions` reste un compteur cumulatif des nouveaux verdicts
depuis le démarrage (ou rechargement du fournisseur). Les compteurs
`last_qualification.*.resolution_verdicts` représentent les verdicts des
groupes effectivement terminés durant la requête concernée, y compris les
verdicts lus en cache. Les groupes interrompus ne sont pas comptabilisés
comme terminés. Les exclusions de cette requête restent distinctes du
compteur cumulatif.

Les réponses Newznab et stream Stremio indiquent également dans leurs en-têtes :

- `X-DDL-Search-Partial` et `X-DDL-Search-Cached` (recherche explicite) ;
- `X-DDL-Qualification-Status` : `complete`, `timeout`, `budget_exhausted`
  ou une limite normale de page/groupes, selon la sortie ;
- `X-DDL-Request-ID` : corrélation avec l'instantané du dernier appel ;
- Newznab uniquement : `X-DDL-Total-Exact` indique si l'intégralité des
  groupes et des fournisseurs a été examinée ; `X-DDL-Next-Offset` indique
  une reprise disponible, quand la qualification a progressé.

Une source restée sans réponse dans le délai, ou en pause, figure dans
`sources_stalled` du bilan, ses versions sous `source_lente` ; une source dont
les liens sont en échec compte sous `source_en_echec`. Tant que ces versions
restent sans verdict, `X-DDL-Total-Exact` vaut `false` et la réponse Stremio
n'est pas mise en cache.

`timeout` signifie que le délai a manqué : des versions n'ont pas eu leur
chance, ou il est tombé avant le moindre verdict. Une source seule restée muette
pendant que les autres répondaient laisse le statut `complete`.

`complete` signifie que la qualification du périmètre a terminé son parcours et
non que tous les candidats ont été acceptés. En Newznab, le bilan conserve les
motifs d'exclusion et les nombres de groupes examinés/restants. Une page normale
limitée ne signifie pas une panne. Aucun candidat non qualifié n'est publié.

Les clients existants peuvent ignorer les nouveaux en-têtes : les schémas
Newznab et Stremio restent inchangés ; les valeurs de pagination ont été corrigées. Stremio ne demande plus de mise en cache HTTP d'une
réponse partielle ou interrompue. Le budget, les limites, le contrôle d'accès et
le comportement RDT demeurent inchangés.

## Bilan de la vérification par fournisseur

`last_qualification.<sortie>.qualification` (et `qualification` dans la réponse
du diagnostic de la console) :

| Champ | Sens |
|---|---|
| `budget_seconds`, `elapsed_seconds` | délai commun accordé et durée réelle |
| `budget_exhausted` | le délai a manqué à des versions dont la source n'est pas en cause |
| `limit_reached` | un fournisseur a atteint son plafond (`MAX_QUALIFY`, ou 30 groupes Stremio) |
| `providers.<id>.groups` / `verified` / `cached` / `usable` / `open` | versions concernées, vérifiées, déjà connues, utilisables, sans verdict |
| `providers.<id>.seconds` / `queued_seconds` | temps passé à vérifier, dont attente du quota du domaine |
| `providers.<id>.cut` / `cancelled` | interrompues à la fin du délai, ou devenues inutiles |
| `providers.<id>.circuit` | `ferme`, `pause_echecs` ou `pause_delai` |
| `providers.<id>.open_reasons` | `delai`, `pause`, `echec`, `limite`, `inutile` |

Aucun nom de release, adresse, clé ni jeton n'y figure.

## Recherches enchaînées et pagination

Le cache inclut le type de média, les identifiants, le titre, la saison et
l'épisode. La requête série conserve les mots et années du titre en l'absence
d'un marqueur de saison/épisode explicite ; les paramètres contradictoires
renvoient une erreur Newznab 201. Le namespace du cache est renouvelé sans
supprimer l'index, ni les résolutions, ni les tâches existantes.

La page annoncée aux clients est de 50 (100 reste accepté). Après une
qualification interrompue, le total Newznab est un majorant calculé à partir
des versions rendues et de celles restant à examiner, sans ajouter les places
non remplies. La reprise (gardée `CACHE_TTL_POSITIVE` secondes) retient les
identifiants rendus et ceux constatés morts, pas une position : une version
restée sans verdict revient à la page suivante, une publication apparue entre
deux pages n'est pas perdue. Une recherche relancée (`offset=0`) remplace la
reprise précédente.

Limite : quand le délai coupe une page, elle reste courte et ne contient que des
versions vérifiées. Sonarr et Radarr n'en demandent alors pas d'autre ; un
client à pas fixe arrêté au total peut manquer la fin. La recherche suivante
repart des verdicts acquis (D49).

Les fournisseurs HTTP isolés peuvent retourner explicitement un
`SearchOutcome` via `status` et `releases`. Les réponses historiques sans
`status` restent acceptées. Un état `verification_required` ne publie
aucune édition ; les intégrations existantes doivent adopter ce contrat
pour distinguer une vérification d'une réponse réellement vide.

## Recette isolée

Les tests utilisent les catalogues synthétiques du projet et le serveur HTTP
local. Ils couvrent les recherches partielles mises en cache, la durée de cache,
les résultats vides/filtrés, le refus explicite d'une source exigeant une
vérification, la qualification interrompue et les réponses Newznab.

```sh
uv run pytest -q tests/test_search.py tests/test_outputs.py tests/test_search_sequence.py
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest -q --cov=ddl_bridge --cov-fail-under=80
```
