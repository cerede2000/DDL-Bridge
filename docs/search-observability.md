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
`last_search.cached` et `last_qualification` par sortie. Les rapports correspondent
à la dernière requête terminée de chaque type ; ils ne sont pas corrélés à un
identifiant de requête et ne contiennent ni titre, ni lien, ni jeton.

Les réponses Newznab et stream Stremio indiquent également dans leurs en-têtes :

- `X-DDL-Search-Partial` et `X-DDL-Search-Cached` (recherche explicite) ;
- `X-DDL-Qualification-Status` : `complete`, `timeout`, `budget_exhausted`
  ou une limite normale de page/groupes, selon la sortie.

`complete` signifie que la qualification du périmètre a terminé son parcours et
non que tous les candidats ont été acceptés. En Newznab, le bilan conserve les
motifs d'exclusion et les nombres de groupes examinés/restants. Une page normale
limitée ne signifie pas une panne. Aucun candidat non qualifié n'est publié.

Les clients existants ignorent les nouveaux en-têtes : les corps Newznab et
Stremio sont inchangés. Stremio ne demande plus de mise en cache HTTP d'une
réponse partielle ou interrompue. Le budget, les limites, le contrôle d'accès et
le comportement RDT demeurent inchangés.

## Recette isolée

Les tests utilisent les catalogues synthétiques du projet et le serveur HTTP
local. Ils couvrent les recherches partielles mises en cache, la durée de cache,
les résultats vides/filtrés, le refus explicite d'une source exigeant une
vérification, la qualification interrompue et les réponses Newznab.

```sh
uv run pytest -q tests/test_search.py tests/test_outputs.py
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest -q --cov=ddl_bridge --cov-fail-under=80
```
