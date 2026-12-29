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

Une source hors de sa part de délai figure dans `sources_stalled` du bilan, ses
versions non vérifiées sous `source_lente` ; une source dont les liens sont en
échec compte sous `source_en_echec`. Dans les deux cas `X-DDL-Total-Exact` vaut
`false`, aussi sur les pages suivantes, et la réponse Stremio n'est pas mise en
cache.

`complete` signifie que la qualification du périmètre a terminé son parcours et
non que tous les candidats ont été acceptés. En Newznab, le bilan conserve les
motifs d'exclusion et les nombres de groupes examinés/restants. Une page normale
limitée ne signifie pas une panne. Aucun candidat non qualifié n'est publié.

Les clients existants peuvent ignorer les nouveaux en-têtes : les schémas
Newznab et Stremio restent inchangés ; les valeurs de pagination ont été corrigées. Stremio ne demande plus de mise en cache HTTP d'une
réponse partielle ou interrompue. Le budget, les limites, le contrôle d'accès et
le comportement RDT demeurent inchangés.

## Recherches enchaînées et pagination

Le cache inclut le type de média, les identifiants, le titre, la saison et
l'épisode. La requête série conserve les mots et années du titre en l'absence
d'un marqueur de saison/épisode explicite ; les paramètres contradictoires
renvoient une erreur Newznab 201. Le namespace du cache est renouvelé sans
supprimer l'index, ni les résolutions, ni les tâches existantes.

Après une qualification interrompue, le total Newznab est un majorant calculé
à partir des groupes qualifiés et des groupes restant à examiner, sans
ajouter les places non remplies. Les curseurs conservent la position et le
nombre effectivement retourné, distinct d'un offset avancé de la taille
d'une page. Un offset de compatibilité est conservé pour ce dernier cas ;
la réponse indique l'offset réel. Suivre `X-DDL-Next-Offset` lorsque présent
ou relancer la même page si aucune progression n'a été possible. Un client
tiers qui ignore les états partiels et s'arrête sur une page courte peut
nécessiter une nouvelle recherche : aucun total artificiel n'est annoncé
pour contourner ce comportement.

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
