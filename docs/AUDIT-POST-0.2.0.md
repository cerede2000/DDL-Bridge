# Correctifs après l'audit de la version 0.2.0

Audit indépendant de `98e14d621b639344a84073aaa6787e4bf63d6427` (image
`:sha-98e14d6`). Correctifs : version 0.2.1. Niveaux de preuve : voir
[VALIDATION.md](VALIDATION.md). Rien n'a été essayé sur le serveur réel.

## P1-1 — Limites Newznab appliquées avant la vérification

- **Constat** : avec `max_results: 1`, une édition 2160p morte et une 1080p
  disponible rendaient 0 résultat.
- **Cause** : `limit_groups()` coupait la liste avant `usable_groups()`.
- **Correctif** : les places (`ranking.Quota`) sont comptées pendant la
  vérification. Seule une version remettable en prend une ; une version dont la
  place est prise n'est pas vérifiée. Le curseur de page garde les places
  prises. Le total annoncé reste un majorant et devient exact à la dernière page.
- **Corrigé au passage** : après des pages vides (budget épuisé), l'en-tête
  `X-DDL-Next-Offset` pouvait reculer et faire boucler un client qui le suit ;
  la suite avance désormais toujours.
- **Différences voulues** : recherche de saison, limites par épisode ou pack ;
  flux des nouveautés, aucune limite ; Stremio compte des flux, Newznab des
  groupes d'éditions (tableau dans [PROFILES.md](PROFILES.md)).
- **Fichiers** : `api/newznab.py`, `search/ranking.py`, `admin/diagnose.py`.
- **Tests** : `tests/test_limits.py` (édition morte, suites de mortes, 1/5/20,
  par résolution, pagination, budget, cache, aucun résultat, deux sources,
  saison, flux, Stremio, diagnostic).
- **Impact** : GUID et ordre inchangés ; une recherche de saison avec
  `max_results` rend davantage de résultats qu'avant.
- **Limite** : au-delà de `MAX_QUALIFY` vérifications neuves, la page reste
  courte et la suivante reprend.

## P1-2 — La recherche de diagnostic publiait dans le flux RSS

- **Constat** : un titre cherché dans la console apparaissait ensuite dans le
  flux surveillé par les Arr.
- **Cause** : la console utilisait `provider_results()`, qui indexe.
- **Correctif** : même moteur avec `publish=False`. Identités calculées sans
  écrire (`SearchEngine.preview`), réponses gardées en mémoire, vérification de
  liens sans trace (`Resolver.observer`), métriques séparées. Le test d'un
  fournisseur suit le même mode. Aucune migration.
- **Fichiers** : `search/engine.py`, `search/metrics.py`,
  `resolve/pipeline.py`, `admin/diagnose.py`, `admin/routes.py`,
  `admin/static/app.js`.
- **Tests** : `tests/test_diagnostic_isolation.py` (flux et base identiques,
  avec et sans vérification, cache existant, rafraîchissement forcé, fichier
  substitué, remise et NZB intacts, aucun appel d'écriture RDT, recherche
  ultérieure, recherches simultanées, test de fournisseur).
- **Impact** : une recherche de diagnostic ne remplit plus l'index ni le cache
  persistant.
- **Limite** : elle appelle réellement la source ; un refus d'accès constaté par
  la console suspend la source, comme voulu.

## P1-3 — Un ancien billet pouvait rouvrir un circuit réinitialisé

- **Constat** : réinitialiser pendant une requête, puis la voir refusée,
  rouvrait le circuit pour 300 s.
- **Cause** : `reset()` supprimait l'état, et la génération repartait de zéro.
- **Correctif** : numéros de génération jamais réutilisés ; l'échec d'un appel
  antérieur à une réinitialisation n'est pas mis en cache ; la réinitialisation
  manuelle efface les erreurs mémorisées ; les réinitialisations automatiques
  (identifiants, configuration) conservent l'attente `Retry-After` en cours ; le
  flux RSS voit aussi un changement d'identifiants.
- **Fichiers** : `search/health.py`, `search/engine.py`,
  `search/provider_cache.py`, `services.py`, `admin/routes.py`.
- **Tests** : `tests/test_breaker_reset.py`.
- **Impact** : après un changement de configuration, une source limitée en débit
  reste en attente jusqu'à l'échéance demandée (bouton « Réinitialiser » pour
  passer outre).

## P1-4 — Retour arrière impossible avec les nouveaux profils

- **Constat** : `270489f` refuse `max_results` (`extra_forbidden`) ; la
  procédure ne sauvegardait pas de quoi revenir.
- **Cause** : procédure incomplète. L'ancien code, strict, ne peut pas changer.
- **Correctif** : `scripts/stack/backup.sh`, `update.sh`, `rollback.sh`
  ([INSTALLATION.md](INSTALLATION.md)). La base n'est jamais restaurée sans
  option explicite.
- **Tests** : `lab/rollback_test.sh`, pile Docker jetable depuis `270489f` puis
  depuis `98e14d6` : GUID, NZB, remises, jetons et secrets conservés ; retour
  avec et sans restauration de la base.
- **Limite** : un retour sans sauvegarde d'avant la mise à jour demande de
  retirer à la main les nouveaux champs.

## P2-1 — Droits d'écriture de la console sur tout `/config`

- **Cause** : un seul dossier pour les profils, les fournisseurs et les plugins.
- **Correctif** : variable facultative `PROFILES_DIR`, `compose.profiles.yaml`.
  Sans elle, le chemin historique reste.
- **Contrat modifié** : la console n'écrit plus à travers un lien symbolique qui
  sort de son dossier ou désigne `providers.yaml` ou un plugin. Le test
  `test_a_linked_profiles_file_stays_a_link`, qui exigeait l'inverse pour un
  lien sortant, est remplacé.
- **Fichiers** : `config.py`, `config_reload.py`, `services.py`,
  `admin/profiles_admin.py`, `Dockerfile`, `compose.profiles.yaml`.
- **Tests** : `tests/test_admin.py`.

## P2-2 — `main` en retard, tag `test` déplacé avant validation

- **Cause** : le workflow publiait, puis essayait.
- **Correctif** : essai de l'image candidate, publication sous le seul commit,
  relecture et nouvel essai, puis seulement `:test`, sur le même digest. Plus de
  tag `latest`. `main` est un ancêtre de la branche livrée : une PR en avance
  rapide, sans conflit, la régularise.
- **Fichiers** : `.github/workflows/publish.yml`, `ci.yml`.

## Relecture indépendante des correctifs

Neuf remarques, toutes corrigées avant livraison.

| Remarque | Correctif |
|---|---|
| `rollback.sh` pouvait laisser une base tronquée ou le service arrêté, et perdre ce qui était créé pendant la sauvegarde | service arrêté du début à la fin, base copiée à côté puis renommée, message de reprise |
| Le profil de `PROFILES_DIR` n'était pas restauré | restauré là où l'ancienne image le lit |
| Une source lente pouvait vider toutes les réponses (défaut antérieur) | qui consomme seule tout un délai compte comme un échec ; pause au troisième |
| Une pile à plusieurs `-f` perdait son dossier de profils à la mise à jour | les fichiers du conteneur sont repris |
| Stremio : `max_per_resolution` ne voyait que les 30 premiers groupes | les groupes écartés ne comptent plus |
| Un curseur de page pouvait sauter un résultat | la suite la moins avancée est gardée |
| Le diagnostic pouvait annoncer à tort un fichier substitué | emplacements ambigus ignorés, réponses copiées |
| `rollback.sh` ne transmettait pas `SERVICE` ; port 8787 en dur | corrigés |

Tests : `tests/test_postaudit_review.py` (échouent sans le correctif),
`lab/rollback_test.sh` (deux fichiers Compose, retour vers un dossier de
profils).

## Validation

599 tests réussis, 1 ignoré (droits en lecture seule, l'exécution se faisant en
root), couverture 90 % ; `uv lock --check`, Ruff, Mypy, validation Compose ;
`lab/rollback_test.sh` depuis `270489f` et `98e14d6` ; `scripts/image.sh` et
`lab/run_lab.sh` (Prowlarr, Sonarr, Radarr, RDT Client, AIOStreams, MediaFlow,
médias synthétiques). Le digest de l'image publiée figure dans le compte rendu
de livraison et dans l'annotation « Image publiée » du workflow : l'inscrire ici
changerait la révision qu'il désigne.

## Restent à confirmer sur le serveur réel

Vrais fournisseurs et débrideur, version de RDT Client déployée, lecture dans un
lecteur Stremio, droits du dossier de profils, procédure Cockpit sur la pile
réelle (`compose.yml`, secrets en fichiers).
