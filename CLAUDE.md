# DDL Bridge FR

Service Docker d'indexation, de recherche fédérée et de fourniture de liens DDL.
Cahier des charges de référence : document privé, hors du dépôt public
(`/mnt/project-files/ddl-bridge-fr/Prompt-Claude-DDL-Bridge.md` sur la machine
de développement). Pour le périmètre actuel, la décision du mainteneur du
30/12/2026 dans [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) est prioritaire :
elle remplace les demandes de transport vidéo/cache 4K, annule D72 et prévaut
sur les spécifications historiques incompatibles. Lire aussi le
[PROMPT-CLAUDE-RECENTRAGE.md](docs/PROMPT-CLAUDE-RECENTRAGE.md).

## Invariants (ne jamais les casser)

1. Un seul moteur de recherche (`src/ddl_bridge/search`), deux sorties
   indépendantes : `api/stremio.py` et `api/newznab.py`.
2. Prowlarr est obligatoire pour les Arr. Le bridge n'est jamais configuré
   directement dans Sonarr ou Radarr.
3. Stream : addon Stremio privé pour AIOStreams. AIOStreams, le lecteur ou
   leur proxy externe transportent les octets ; aucune lecture ne passe
   par Prowlarr, RDT ou DDL Bridge.
4. RDT Client est le seul gestionnaire de téléchargement DDL.
5. Le bridge ne transfère aucun média : pas de téléchargement, pas de proxy,
   pas de transcodage, pas de stockage de film. Seulement métadonnées, petits
   NZB de liaison, redirections contrôlées, sondes de métadonnées bornées
   et appels bornés au service solver (turnsolver) pour le rendu, la
   résolution de liens et l'obtention de jetons. Aucun cache vidéo, proxy
   HTTP/HLS, relayage Range ni appel MediaFlow ; aucune option ne doit
   pouvoir réactiver le transport dans la cible.
6. Le service solver (turnsolver) est le seul point d'entrée pour le rendu
   JavaScript, la résolution de liens protégés et les challenges. Les
   plugins y accèdent exclusivement par le SDK (`context.solver`). Aucun
   plugin n'appelle turnsolver directement, ne lance de navigateur headless
   ni ne résout de CAPTCHA lui-même.
7. Cache local des métadonnées, recherches et constats bornés (SQLite et
   mémoire selon leur nature) ; cloisonner compte, profil et usage lorsque
   nécessaire. Le cache de résolution (dl-protect) est géré par turnsolver,
   hors du périmètre du bridge ; le bridge ne tient aucun cache de
   résolution propre. Pas de cache vidéo, cache tiers ni télémétrie.
8. Rien n'est publié (GitHub, GHCR) et aucun service existant n'est touché sans
   autorisation explicite.
9. Le noyau possède toutes les fonctions communes réutilisables (HTTP,
   sessions, solver, renderer, débrideurs, qualification, quotas,
   diagnostics), y compris la façade vers le service solver (turnsolver) :
   rendu JavaScript, résolution de liens protégés, obtention de jetons de
   challenge. Les plugins accèdent à ces fonctions par le SDK, jamais par
   appel direct au service. Les plugins implémentent les particularités de
   la source ; leur migration est confiée à leurs agents, après
   stabilisation du SDK.
10. Le SDK expose un point de passage générique vers les endpoints des
    addons turnsolver. L'ajout d'un addon à turnsolver ne nécessite pas de
    modification du moteur ni du SDK : le plugin déclare l'addon et
    l'endpoint, le SDK route l'appel.

## Référence permanente : DDLArr Suite

Avant toute nouvelle fonctionnalité ou modification significative du noyau,
examiner les fonctionnalités équivalentes de DDLArr Suite
(`https://github.com/z-m-g/ddlarr-suite`). Identifier ce qui existe déjà dans
DDL Bridge, ce qui peut être adapté et ce qui doit être écarté. Privilégier la
réutilisation des algorithmes, contrats, tests et composants compatibles avec
l'architecture de référence. Ne pas dupliquer une fonction commune existante.
Respecter les licences et documenter toute réutilisation dans
`THIRD_PARTY_NOTICES.md`.

Cette étude est systématique, pas facultative. Chaque reprise est consignée dans
[docs/ETUDE-DDLARR.md](docs/ETUDE-DDLARR.md) : dépôt et commit source, fichiers,
fonctionnalité, décision (reprise, adaptation, rejet), justification, licence,
essais. Ne jamais importer DDLArr comme dépendance, ne pas copier son
architecture, et ne pas reprendre le traitement automatique des vérifications
humaines, les caches distants de résolution ni ce qui contredit la politique
réseau du bridge.

## Repères

- Recherche : `search/engine.py` (cache par fournisseur, coupe-circuit,
  métriques, classement). Un échec n'est jamais un résultat vide. Ce qui est
  gardé ou partagé est copié (`_detached`) : `superseded` se marque en place.
- Solver (turnsolver) : client `resolve/solver_client.py`, politique et façades
  par instance `resolve/renderer.py`, contrat plugin `sdk/solver.py`.
- Vérification : `resolve/schedule.py` (une file par source, délai commun) ;
  tout appel à une source passe par `candidates()` ou `resolve()`, qui respectent
  la pause.
- Pagination : la reprise désigne des identifiants, pas une position ; contraintes
  de Prowlarr/Sonarr/Radarr dans `docs/upstream.md`, banc `lab/pagination/`.
- Identité des releases : ne jamais y faire entrer un détail ajouté au parseur ;
  l'empreinte d'instance est figée par un test (`tests/test_providers.py`).
- Console : `admin/` sous `/admin` ; `textContent` seulement, aucun lien ni
  secret dans une réponse ; elle n'agit jamais sur RDT.
- Diagnostic (console) : `publish=False` et `Resolver.observer()` ; il n'écrit
  rien que les sorties lisent. Limites de profil : après vérification
  (`ranking.Quota`).
- Exploitation : `scripts/stack/` (essais : `lab/rollback_test.sh`,
  `lab/compose_test.sh`) ; ne réécrire que l'image du service visé.
- Docs : `ARCHITECTURE.md` (normative), `STREAM.md` (cible),
  `ADMIN.md`, `PROFILES.md`, `EXPLOITATION.md`, `RECETTE.md`, `TURNSOLVER.md`.

## Commandes

```bash
uv sync                                   # dépendances verrouillées (Python 3.12)
uv run pytest -q                          # tests
uv run ruff check . && uv run ruff format --check .
uv run mypy src
docker compose config -q                  # validation Compose
scripts/image.sh                          # image du dernier commit, vérifiée
lab/run_lab.sh                            # banc Prowlarr/Arr/RDT jetable
```

## Méthode

- Développement courant : Sonnet (effort high). Difficulté d'identité RDT,
  sécurité, ou deux échecs reproductibles : sous-agent
  `.claude/agents/architecture-review.md` (Opus, lecture seule).
- Après chaque lot : tests, `docs/PROGRESS.md`, `docs/RESUME.md`, commit local,
  puis bundle (voir `docs/RESUME.md`).
- Secrets : jamais dans Git ni dans les logs. Variables `_FILE`.

## Compact Instructions

Lors d'un résumé de contexte, conserver : les invariants ci-dessus, le lot en
cours et le prochain geste de `docs/RESUME.md`, les tests qui échouent et leur
cause, les décisions de `docs/DECISIONS.md`. Après reprise : `git status`,
`git log --oneline`, lire `docs/RESUME.md` puis `docs/PROGRESS.md`.
