# Avancement

- [x] Analyse des dépôts de référence (`upstream.md`)
- [x] Initialisation : CLAUDE.md, docs, sous-agent Opus
- [x] Lot 1 : moteur, fournisseurs, Stremio, Newznab
- [x] Lot 2 : remise RDT
- [x] Lot 3 : extensions, Docker, CI, documentation
- [x] Banc réel Prowlarr/Sonarr/Radarr/RDT/AIOStreams
- [x] Revue de sécurité (Opus) et corrections
- [x] Image de test publiée : `ghcr.io/cerede2000/ddl-bridge-fr:test`
- [x] Audit externe de ca8ce07 : corrections P0, P1, P2 (`AUDIT-ca8ce07.md`)
- [x] Audit externe de 00f212e : quatre P1, deux relectures, MediaFlow sur le
      banc, image par commit (`AUDIT-00f212e.md`)
- [x] Audit externe de bd8ec77 : deux anomalies (`AUDIT-bd8ec77.md`), fusion et
      publication autorisées par l'utilisateur
- [ ] Recette isolée par l'utilisateur (`recette/`)
- [ ] Retours de l'essai par l'utilisateur

### Lot 0.9.0 — noyau et réutilisation de DDLArr (2026-12-30)

- [x] DDLArr Suite (76e9982) étudiée ; consigne permanente dans `CLAUDE.md`,
      décisions dans `ETUDE-DDLARR.md`
- [x] Métadonnées : TMDB, Wikidata, Cinemeta, sources isolées, budget commun
- [x] SDK 1.3 : fonctions de nommage publiques, correspondance des titres, année
- [x] Recherches et résolutions dédupliquées, échéance globale, annulation
- [x] Revue indépendante : six défauts, un septième relevé par la suite
      complète, tous corrigés avec un essai
- [x] Recettes simulées, mise à jour et retour arrière depuis 565bd31, banc
      Prowlarr/Sonarr/Radarr/RDT
- [x] Image `sha-8e66c25` publiée avec l'accord du mainteneur
- [ ] Recette par l'utilisateur, fusion sur son accord

### Lot local — métadonnées et configuration à chaud

Base : 4b7eb07. Métadonnées déclarées normalisées, affichage des codecs et de
la VO, diagnostic des rejets, déduplication stricte par identité, distinction
des éditions d'un même fournisseur. Rechargement automatique sur fichier
stable, préparation isolée, bascule sous verrou lecteurs/rédacteur, retrait
des références périmées, maintien des tâches et secrets. Tests synthétiques
dans `tests/test_hot_reload.py`. Aucune publication ni modification des
services de l'utilisateur.

### Lot local — SafeHttp HTTP/2 (2026-12-29)

Base vérifiée : main et image déclarée `7cea58c8057a3cdb1da0fb16bd938fd3342c6bec`
sont la même révision Git. Branche locale `lab/safehttp-http2`. Aucune
publication GHCR/GitHub, aucune action sur le serveur. Mise à jour limitée :
opt-in booléen par instance, transport et pool gardé, HTTP/1.1 disponible,
diagnostic protocole et silence des traces HTTP/2/HPACK, dépendances de
production verrouillées, recettes Cockpit dans `docs/LAB-HTTP2.md`.

Validation locale :
- uv 0.11.32, `uv lock --check`, `uv sync --frozen` OK. Installation
  indépendante `--no-dev --no-editable` OK : h2 4.4.1, httpx 0.28.1,
  httpcore 1.0.9, hpack 4.2.0, hyperframe 6.2.1 ; licences MIT pour les
  trois nouveaux paquets, textes présents dans les distributions.
- Ruff check, format et mypy : OK.
- Suite complète intermédiaire : 408 tests réussis, couverture 88,06 %
  (seuil 80 %), 274,51 s ; 14 tests HTTP/2 inclus. Les cinq tests ajoutés
  ensuite (YAML, Newznab/diagnostic, null, refus, logs) ont été validés avec
  l'ensemble final de 19 tests ciblés. Pas de seconde exécution complète.
- TLS/ALPN réel local : H2/H1, repli H1, TLS hostname, DNS/IP et domaine,
  redirections, en-têtes explicites, buffers, délais, limitation de streams,
  cookies isolés, refus HTTP et rechargement. Pas de mock du transport.
- Docker non installé dans l'environnement : image finale non construite,
  contrôles Compose/Docker et recette réelle impossibles ici. Le smoke
  Docker vérifie désormais les imports. Plugins externes non présents
  dans le dépôt. RDT du lab, serveur et endpoints Movix non sollicités.

### Évolution 2026-12-29 (base 270489f)

- [x] Lot 1 : cache par fournisseur (migration 0006), coupe-circuit, métriques ;
      douze défauts trouvés en relecture corrigés (circuits du flux RSS séparés,
      verdicts tardifs ignorés, release aberrante isolée, secrets relus dans la
      clé de cache, appels identiques partagés…).
- [x] Lot 2 : détails HDR/audio/sous-titres/édition, filtres et classement de
      profils (`PROFILES.md`), limites. 526 tests, Ruff et Mypy au vert.
- [x] Lot 3 : console d'administration (`ADMIN.md`), essayée dans Chromium
      (bureau et mobile).
- [x] Relecture de sécurité : un défaut grave et cinq moyens corrigés.
- [x] Mise à jour et retour arrière sur une base écrite par 270489f : GUID,
      releases, NZB, remises et empreintes identiques.
- [x] Image locale et banc Prowlarr / Sonarr / Radarr / RDT / AIOStreams /
      MediaFlow.
- [x] Image `:sha-98e14d6` publiée (GitHub Actions 52495790563).
- [ ] Recette par l'utilisateur (`RECETTE.md`).

## Correctifs post-audit 0.2.0 (2026-12-29)

- [x] P1 : limites de profil après vérification (`test_limits.py`).
- [x] P1 : diagnostic sans publication (`test_diagnostic_isolation.py`).
- [x] P1 : billets du coupe-circuit périmés (`test_breaker_reset.py`).
- [x] P1 : sauvegarde, mise à jour, retour arrière (`lab/rollback_test.sh`).
- [x] P2 : dossier de profils dédié (`PROFILES_DIR`).
- [x] P2 : publication après validation ; PR vers `main`.
- [x] Relecture indépendante : neuf remarques corrigées. 599 tests, 1 ignoré,
      couverture 90 %.
- [ ] Recette par l'utilisateur (`RECETTE.md`).

## Stabilisation 0.2.2 (2026-12-29)

- [x] P1 : part de délai par fournisseur (`test_provider_isolation.py`).
- [x] P2 : objets des caches isolés (`test_cache_isolation.py`).
- [x] P2 : scripts Compose limités au service visé (`test_compose_image.py`,
      `lab/compose_test.sh`).
- [x] P2 : pagination (`test_pagination_stable.py`).
- [x] Relecture Opus : dix constats corrigés.
- [x] Bancs et essais de l'image ([AUDIT-POST-0.2.1.md](AUDIT-POST-0.2.1.md#validation-commit-f79b626-code-identique-à-la-livraison)).
- [x] Image publiée `sha-c31dc19` et PR 2.
- [ ] Recette par l'utilisateur (`RECETTE.md`).

## 0.3.0 : remises protégées, demandes d'action, navigateur (2026-12-29)

- [x] Intégration des trois lots livrés, deux relectures Opus, défauts corrigés
      (`test_integration_review.py`).
- [x] Bac à sable de Chromium et isolation réseau (`lab/manual_browser_test.sh`).
- [x] Images publiées après essai en CI : `sha-c3677b4` et
      `sha-c3677b4-browser` (page réelle à travers le proxy).
- [ ] Recette par l'utilisateur (compose : `examples/compose.ddlbridge.yaml`).

## 0.4.0 : FlareSolverr externe et langue des titres (2026-12-29)

- [x] Service de rendu central, SDK 1.1, domaines dérivés, console,
      `renderer-test` (`test_renderer.py`).
- [x] `DDL_SEARCH_LANGUAGE`, groupes, fournisseurs, TMDB, replis
      (`test_language.py`).
- [x] Deux revues Opus (rendu : 10 constats ; non-régression : 8), corrigés.
- [x] Vrai FlareSolverr 3.5.2, banc des Arr, retour arrière depuis la 0.3.0.
- [x] Image publiée : `sha-f00a590` (CI verte, digest relu).
- [ ] Recette par l'utilisateur.
- [x] 0.5.0 : navigateur manuel et ancien proxy retirés, essais en parallèle.
- [x] Publication de la candidate 0.5.0 `sha-eae918b` et `test` (Actions
      52611726023, digest relu). PR 2 fusionnée sur `main` avec accord
      pour une version de test uniquement.
- [ ] Recette avec les fournisseurs et plugins réels de l’utilisateur.

## Stabilisation 0.2.3 (2026-12-29)

- [x] Lot 1 : une file de vérification par fournisseur (`test_scheduling.py`).
- [x] Lot 2 : pagination, trois clients d'essai (`test_pagination_clients.py`),
      vrai Prowlarr/Sonarr/Radarr (`lab/pagination/`).
- [x] Revue Opus : dix défauts corrigés (`test_scheduling_review.py`).
- [x] Seconde revue Opus : six défauts corrigés.
- [x] Suite complète trois fois avec couverture (801 réussis), image, mesures
      ([AUDIT-POST-0.2.2.md](AUDIT-POST-0.2.2.md)).
- [x] Publication de l'image (`sha-1302806`) et PR 2.
- [ ] Recette par l'utilisateur (`RECETTE.md`).

## Branche isolée feature/interaction-delivery — 2026-12-29

- [x] CAS de remise RDT, tentative persistée et réconciliation sans renvoi aveugle.
- [x] Sélection stricte, provenance, contrôles des miroirs au dernier instant.
- [x] Signaux SDK optionnels, attente SQLite après grab, API privée de reprise/annulation.
- [x] Recette locale ciblée, matrice des références et limites dans INTERACTION-DELIVERY-LAB.md.
- [ ] Fusion après lot de Claude, image Docker, validation des versions réelles des plugins.
- [ ] Adaptations autorisées par plugin pour une session reprise et preuve applicative.
- [ ] Coordination navigateur dédiée, file avant grab, édition équivalente et nouvelle intention explicite.

### Lot isolé — reprises interactives et éditions équivalentes

Voir [INTERACTION-SESSIONS-LAB.md](INTERACTION-SESSIONS-LAB.md) : console,
attentes avant/après grab, hooks SDK, sélection prépublication et tests
synthétiques. Fusion avec Claude, adaptation des plugins réels et recette
Docker à faire. Aucune publication/deploiement.

### Lot isolé — navigateur embarqué

- [x] Console interactive, contrôleur Chromium, sessions et fermeture isolées.
- [x] Proxy de sortie HTTPS limité par session, DNS et adresses publiques.
- [x] Overlay Compose optionnel, deux clés distinctes et sandbox.
- [x] Tests synthétiques des contrôles et des routes privées.
- [ ] Construction/recette Docker et Chromium réel (non disponibles localement).
- [ ] Fusion Claude et adaptation/reprise métier de chaque plugin.

### 0.4.0 — FlareSolverr externe, langues, SDK 1.1 (2026-12-29)

- [x] FlareSolverr partagé, domaines déduits des fournisseurs, `renderer-test`.
- [x] Langue des titres cherchés, par fournisseur ou groupe.
- [x] SDK 1.1 fusionné avec la branche Codex : un seul contrat, `render-check`.
- [x] Filtre réseau imposé au navigateur ; `FLARESOLVERR_EGRESS_VERIFIED` retiré.
- [x] Revue de sécurité (Opus) du rendu filtré : huit défauts corrigés.
- [x] Image publiée : `sha-f00a590` (CI verte, digest relu).
- [ ] Recette par l'utilisateur.
- [x] 0.5.0 : navigateur manuel et ancien proxy retirés, essais en parallèle.
- [x] Publication de la candidate 0.5.0 `sha-eae918b` et `test` (Actions
      52611726023, digest relu). PR 2 fusionnée sur `main` avec accord
      pour une version de test uniquement.
- [ ] Recette avec les fournisseurs et plugins réels de l’utilisateur.

### 0.6.0 — rendu réel et reprise sur une page de recette (2026-12-29)

- [x] Pages désignées, attente du navigateur, clé Turnstile d'essai.
- [x] Fournisseur d'exemple `recette_coquille`, cinq faux sites, double de RDT.
- [x] Vrai FlareSolverr : 29 rendus, reprise sur la même page, une seule remise.
- [x] Widget Turnstile réel à clé d'essai, hors filtre du bridge.
- [x] Revue de sécurité (Opus) : cinq défauts corrigés avant toute publication.
- [x] Contrat pour l'agent du plugin (`CONTRAT_PLUGIN.md`).
- [ ] Publication de la 0.6.0, sur accord.
- [ ] Essai par l'utilisateur avec son plugin et un domaine HTTPS de recette.

### 0.7.0 — noyau, capacités RDT, Stream et cache 4K (2026-12-30)

- [x] AUD-01 à AUD-11 ([AUDIT-a15601d.md](AUDIT-a15601d.md)).
- [x] Découverte du débrideur et des hébergeurs, natif et compatible.
- [x] Stream AllDebrid à la demande ; cache disque par blocs.
- [x] Console, `compose.stream.yaml`, outil Mac (essayé sous Linux seulement).
- [x] Recettes dans l'image sur doubles (`lab/recette_test.sh`,
      `lab/stream_test.sh`).
- [x] Revue indépendante : treize défauts corrigés.
- [ ] Essai réel : RDT Client, débrideurs, AllDebrid, AIOStreams, VLC, 4K.
- [ ] Fusion et publication, sur accord.

### 0.7.0 — préqualification des débrideurs (2026-12-30)

Socle `b02c25c` fusionné et raccordé au noyau (SDK 1.2, D78 à D85) : service
AllDebrid propre au téléchargement, `context.debrid`, candidats `redirector`,
exemple de plugin, essais de contrat, `inspect-check`. Revue indépendante et
corrections. 1340 essais réussis, 1 ignoré, couverture 91 % ; image construite et
recettes `stream`, `recette`, `flaresolverr`, `compose`, `rollback` réussies.
Rien n'est fusionné, publié ni déployé.


### 30/12/2026 — recentrage architectural approuvé (branche documentaire)

- [x] Décision du mainteneur : [ARCHITECTURE.md](ARCHITECTURE.md), D86–D93.
- [x] Prompt de reprise [PROMPT-CLAUDE-RECENTRAGE.md](PROMPT-CLAUDE-RECENTRAGE.md).
- [x] Périmètre du Stream rectifié : remise de liens et métadonnées, transport
      externe à Bridge. Documentation historique conservée ou signalée.
- [ ] Intégration par Claude : retirer proxy/cache média, mutualiser les
      services partagés, conserver RDT et SDK, valider le contrat AIOStreams.
- [ ] Revue AUD-01 à AUD-11, tests complets, CI et recette contrôlée.

Ce lot est documentaire exclusivement ; les résultats des anciennes suites
ne prouvent pas la conformité de la future architecture. Aucun plugin,
aucun serveur, aucune image ni branche principale modifiés.

### 30/12/2026 — revue corrective (0.8.1)

- [x] REV-01 à REV-09 : comptes, quotas, réponses AllDebrid, contrat Stream,
      identité du fichier, rendu, robustesse, métadonnées.
- [x] Banc des lecteurs avec de vrais AIOStreams, MediaFlow et ffmpeg.
- [x] Deux revues indépendantes : treize puis huit défauts, corrigés avec un
      essai chacun ([AUDIT-0.8.1.md](AUDIT-0.8.1.md)). Suite : 1399 réussis,
      1 ignoré, couverture 91 % ; bancs rejoués sur l'image de `b2b5028`.
- [x] Image `sha-565bd31` publiée avec l'accord du mainteneur.
- [ ] Recette du laboratoire utilisateur ; fusion sur accord.

### 30/12/2026 — recentrage appliqué (0.8.0)

- [x] Transport retiré ; remise Stream par adresse ou redirection, en-têtes sans
      secret ; client AllDebrid et comptes communs ; exemples Stream et Download.
- [x] Suite complète, image, recettes `stream`, `recette`, `compose`, `rollback`,
      et en-têtes à travers AIOStreams 2.39.3.
- [x] Revue indépendante : douze défauts corrigés, essais d'abord en échec ;
      bilan AUD-01 à AUD-11 ([AUDIT-0.8.0.md](AUDIT-0.8.0.md)). Suite : 1327
      réussis (dont deux relancés seuls après correction) puis un essai ajouté,
      1 ignoré, couverture 91 %.
- [x] Image `sha-3448c6c` publiée avec l'accord du mainteneur ; mise à jour
      depuis `92cdd04` et retour arrière essayés.
- [ ] Essais réels ; fusion sur accord.

### Lot 0.10.0 — turnsolver (2026-12-31)

- [x] Invariants révisés, D129 à D132
- [x] Client turnsolver, SDK 2.0 (`context.solver`), moteur sans FlareSolverr
- [x] Proxy filtrant retiré ; essais réécrits, `test_solver_client.py` et
      `test_sdk_solver.py`
- [x] Bancs, Compose, CI et documentation convertis
- [x] Relecture critique : cinq constats, corrigés avec leurs essais
- [x] Image `sha-015b2d0` publiée par la CI avec l'accord du mainteneur
- [ ] Recette par l'utilisateur ([RECETTE-0.10.0.md](RECETTE-0.10.0.md))

### Correctif — recherche lente et grabs gelés (2026-12-31, D133)

Signalé par un retest type Prowlarr : recherche `/api` ~62 s finissant en
`qualification=timeout`, puis grabs en échec 60 s. Moteur seulement (plugins hors
périmètre).

- [x] Recherche `/api` : budget de qualification plafonné à 20 s
      (`SEARCH_QUALIFY_BUDGET_CAP`), indépendant de `qualify_budget_seconds` (que la
      prod relève à 60 s pour la remise/§3). Qualification synchrone conservée
      (recette intacte) ; paresseux écarté (invaliderait la recette) — D133.
- [x] Cache non gelé : `delai_depasse`/`erreur_inspection` ne sont plus persistés
      (`UNRETAINED`, modèle `Crowded`) ; `fresh=True` au grab `/nzb` et à §3 — D133b.
- [x] Deux essais ajoutés (plafond de budget ; un échec de budget ne gèle pas un
      lien) ; relecture critique (reviewer Opus) : garde redirector trop large retirée,
      gel 10 min via `_redirected` vérifié impossible (budget → `delai_depasse`).
- [x] Suite complète verte, ruff/mypy OK.
- [ ] L'utilisateur rebâtit l'image et déploie.
