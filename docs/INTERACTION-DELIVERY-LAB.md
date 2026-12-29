# Remise unique et attente d'une validation — branche d'intégration

Le lot suivant étend cet état historique : [INTERACTION-SESSIONS-LAB.md](INTERACTION-SESSIONS-LAB.md).

Base de travail : c31dc19 (0.2.2), branche `feature/interaction-delivery`.
La branche main observée dans le clone local est 7cea58c. La version **effectivement
en service sur le NAS** reste à confirmer ; ces deux références ne prouvent pas
le déploiement. Aucun changement dans la branche Claude, sur GitHub/GHCR ni sur le NAS.

## Préparer la fusion

Claude travaille sur la qualification équitable et la pagination. Rebaser ou
cherry-picker ce lot après sa livraison ; relire les conflits dans
`services.py`, `resolve/pipeline.py`, `search/engine.py`, et vérifier les numéros
des migrations 0008/0009 (les renuméroter avant déploiement s'ils sont déjà pris).
Ne pas faire deux mises à jour concurrentes de la base réelle.

## Ce que fournit le lot

- RDT : génération SQLite contrôlée par CAS et tentative durable UUID avant
  DdlLinks ; un POST ambigu n'est jamais rejoué automatiquement, même à
  l'expiration de uncertain_hold ou sur 401/403/500. L'authentification est
  renouvelée sur les lectures. Réconciliation de la même tâche et des compteurs.
  Le délai est un seuil d'alerte, non une autorisation de réémettre.
- Le même postUrl ne réarme pas une tâche acceptée ou incertaine ; une tâche
  RDT supprimée ou remplacée est arrêtée. Un nouveau besoin après suppression
  volontaire devra passer par une fonctionnalité explicite de nouvelle intention
  (non incluse).
- Les miroirs stricts restent sélectionnés via group_releases. La requête des
  frères ne coupe plus arbitrairement à 200 lignes, peut retrouver un même
  identifiant d'œuvre même si le titre normalisé diffère, et impose un ordre
  déterministe. Seul le regroupement strict décide ; aucun rapprochement flou.
- Provenance des sources réellement sélectionnées pour le POST dans
  `selected_sources`; aucun lien n'est ajouté au diagnostic. Contrôle du profil
  et des éditions sélectionnées juste avant l'appel. RDT seul crée/télécharge.
- Le SDK 1.0 reste compatible. `InteractionSignal` est optionnel sur SearchOutcome
  ou Resolution ; `InteractionRequired` peut être levé depuis search, details,
  get_links/resolve. Le code HTTP et le sous-motif sont conservés sans URL.
- Après grab uniquement : attentes SQLite privées, dédupliquées, liées à
  l'édition, au profil et à l'empreinte de l'instance/compte. Les miroirs
  disponibles sont essayés avant de demander une intervention. Le webhook
  existant signale une attente une seule fois par remise.
- Les demandes sont consultables via GET /admin/api/interactions. POST
  /admin/api/interactions/resume reçoit id + generation ; le clic est à usage
  unique et **ne confirme pas** la validation : la remise repasse par les
  contrôles du provider et de RDT. L'annulation /cancel invalide la génération
  avant toute tentative ; après envoi incertain, elle ne réarme jamais le POST.

### Configuration et adaptation des plugins

Aucune nouvelle clé providers.yaml requise. Laisser chaque instance, allow_http2,
allow_render, domaines, secrets et RDT tels qu'ils sont. Ne pas ajouter de solveur
ni de service navigateur à cette livraison. Les plugins existants renvoyant déjà
ResolutionState.INTERACTION_REQUIRED sont reconnus. Une liste vide ou un ProviderError
générique ne prouve en revanche rien. Pour un provider qui reçoit un refus
applicatif explicite, à l'endroit où il le connaît :

```python
from ddl_bridge.sdk import InteractionRequired, InteractionSignal

# uniquement après une réponse officielle indiquant réellement une validation
raise InteractionRequired(
    InteractionSignal(
        stage="login",
        reason="human_verification",
        http_status=422,
    )
)
```

Le plugin doit conserver son parcours d'authentification autorisé. Une validation
dans un navigateur externe ne fonctionne pas magiquement dans une session
HTTP différente. Le provider devra posséder un mécanisme officiel de reprise
corrélée avant que ce parcours soit utilisable en réel. Le Bridge ne reçoit
pas les cookies ni les jetons de challenge.

### Séquence

Arr → Prowlarr → Newznab (qualification réelle; aucun faux NZB)
→ grab du NZB → RDT SAB addfile → attente du même postUrl
→ Bridge lit l'identité RDT → qualification des miroirs
→ CAS SQLite (génération, tentative, provenance) → un DdlLinks
→ lecture RDT si incertain → état accepté (distinct du transfert terminé).

Si tous les miroirs sont bloqués après grab : attente → utilisateur valide
via son parcours officiel → reprise admin → nouvelle qualification **sur la
même remise**. Si un miroir est utilisable, aucune interaction n'est nécessaire.

## Écarts et limites

- La branche Claude n'a pas encore livré son ordonnanceur final ; ce lot
  n'implémente pas une autre politique concurrente de budget équitable.
- Pas de rapprochement inter-éditions, pas de changement de GUID/postUrl par
  édition, ni de déduplication globale entre deux primaires différents. La
  garantie est au plus une tentative ambiguë par postUrl, pas exactement une
  fois distribuée. Un HTTP 200 signifie accepté, pas fichier terminé.
- Pas de navigateur intégré, UI supplémentaire ni redirection de l'utilisateur
  vers une page de challenge. Pas de preuve de résultat métier provenant d'un
  navigateur, de récupération du lien déjà révélé, ni de gestionnaire de
  renouvellement par compte. L'API admin permet une demande de requalification
  only; un provider devra supporter sa session officiellement.
- Les blocages avant grab sont diagnostiqués mais ne créent pas de tâche ni
  d'attente RDT. Les signaux de recherche ne construisent pas une file dédiée.
- Une reprise interrompue en état checking n'est pas rejouée automatiquement ;
  à échéance elle devient expired. Pas de nettoyage historique de cette table
  implémenté dans cette passe.
- Les quatre plugins déployés et leurs fichiers récents ne sont pas présents
  dans le clone, leurs parcours réels ne sont pas vérifiés.
- Aucun Docker ni RDT réel dans l'environnement de travail. Aucun média téléchargé.

## Références (observation du code / documentation, pas exécution)

| Projet et référence | Fichiers examinés | Observation / décision |
|---|---|---|
| ddlarr-suite 76e9982c816b2f0a9a62b9ebf99fc47646b2786a (MIT) | indexer/src/scrapers/loadix.ts, indexer/src/utils/loadix.ts, downloader/src/utils/loadix.ts | Découplage métadonnées et révélation, renouvellement mutualisé (inflightRenew), marge d'expiration et temporisation d'échec. Ne pas copier la révélation automatisée; la coordination de session officielle reste un futur lot. Le fichier downloader est identique à main d'après le SHA du blob 5d66c674. |
| Même commit | botasaurus-service/main.py, tests/test_dlprotect.py | Processus navigateur séparé; les tests couvrent notamment cache et santé, non une preuve de résolution réelle. Présence de cache distant et automatisation de challenge : pas repris. |
| D3-vin/Turnstile-Solver-NEW | README et LICENSE sur master | API tâche/résultat; licence éducative, stockage en mémoire et jetons exposés; architecture seulement, pas de code repris. |
| SGAHSCAJASCJ/Turnstile-Solver 20ad8162e2190ca224f6fc654d2d95620e96652e (MIT) | README, LICENSE, app.py, Dockerfile, docker-compose.yml, requirements.txt sur main | API asynchrone; démarrage/arrêt du pool, nettoyage des résultats, UUID. app.py:53 résultats en mémoire; 58–59 cycle de vie, 262 consultation, 297 retrait du résultat. Pas d'authentification ni SQLite dans app.py; compose publie 8000, dépendances non épinglées. Architecture seulement : notre CAS SQLite et contrôles admin sont préférables. Ne pas brancher le solveur. |
| Wawacity-Stremio-Addon 42f5e0c806b910684018b36208431660da4ed140 | README | Usage d'AllDebrid documenté; code et licence non revérifiés dans cette passe. |
| RDT 53f9677, WACustom a08b03a | docs/upstream.md, tests/conftest.py | Références historiques du dépôt; contrat observé par doubles, version réelle non vérifiée. |
| Agora, plugins locaux 1.1.x/Loadix 1.0.2, work/ref-loadix | non disponibles | Aucun portage ou affirmation de compatibilité réelle. |

## Contrôles Cockpit (lecture seule, après image intégrée et testée)

```bash
set -eu
cd /server/stacks/ddlbridge
docker compose config -q
docker inspect --format 'Image={{.Config.Image}} ID={{.Image}}' ddl-bridge
docker exec ddl-bridge ddl-bridge check
curl -fsS http://192.168.1.250:8787/readyz | jq
BASE=http://192.168.1.250:8787
ADMIN=$(docker exec ddl-bridge cat /data/secrets/admin_api_key)
curl -fsS -H "X-Api-Key: $ADMIN" "$BASE/admin/api/interactions" | jq
curl -fsS -H "X-Api-Key: $ADMIN" "$BASE/admin/api/rdt" |
  jq '.deliveries[] | {release, profile, state, detail, send_state, attempt_id, selected_sources}'
unset ADMIN
```

Une fois la validation officielle réalisée, la reprise doit être explicite.
Récupérer l'id et la génération depuis le GET, puis lancer :

```bash
set -eu
BASE=http://192.168.1.250:8787
ADMIN=$(docker exec ddl-bridge cat /data/secrets/admin_api_key)
read -rp 'ID interaction : ' ID
read -rp 'Generation : ' GEN
jq -n --arg id "$ID" --argjson generation "$GEN" '{id:$id,generation:$generation}' |
  curl -fsS -X POST -H "X-Api-Key: $ADMIN" -H 'Content-Type: application/json' \
    --data-binary @- "$BASE/admin/api/interactions/resume" | jq
unset ADMIN
```

Ce POST peut reprendre une tâche de téléchargement existante. Ne l'utiliser
que pour une tâche déjà autorisée. Aucune commande de grab dans cette recette.

### Mise à jour/retour arrière

Ne pas modifier le NAS avant fusion, validation Docker et tag immutable réel.
Sauvegarder le compose, l'image en service (tag et digest), et à l'arrêt
du seul ddl-bridge, réaliser une copie cohérente du volume /data (SQLite, WAL,
secrets) et des fichiers de configuration. Garder hors exposition les
sauvegardes. Pour revenir en arrière : arrêter uniquement ddl-bridge, remettre
son image et le compose sauvegardés, restaurer la copie de /data **seulement
après réconciliation des tâches RDT apparues depuis la sauvegarde**, puis
recréer ddl-bridge. Ne jamais repasser à l'ancien worker avec une remise
incertaine : il peut rejouer DdlLinks. RDT et les autres services restent intacts.

## Recette locale

```bash
uv sync --locked
uv run ruff check src/ddl_bridge tests
uv run mypy src/ddl_bridge
uv run pytest -q
```

Tests de la nouvelle fonctionnalité : `tests/test_delivery_generation.py`.
Le double RDT vérifie le nombre de tâches et le nombre de POST; le test de
migration reconstruit une base version 7 avant upgrade. Les tests ne couvrent
pas un navigateur réel, les plugins du NAS ni le transfert final sur disque.
