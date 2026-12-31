# Journal des versions

## 0.10.0 — 2026-12-31 (candidate, image `sha-015b2d0`)

SDK `2.0` (les plugins 1.0 à 1.3 se chargent sans changement), aucune migration
de base. FlareSolverr est remplacé par
[turnsolver](docs/TURNSOLVER.md) (D129).

### Changements de comportement à connaître
- `SOLVER_ENABLED`, `SOLVER_URL`, `SOLVER_TIMEOUT_MS`,
  `SOLVER_MAX_CONCURRENCY` remplacent les `FLARESOLVERR_*`. Seul
  `FLARESOLVERR_ENABLED` est encore lu, avec un avertissement.
- Le profil Compose `browser` devient `solver` ; le réseau interne disparaît.
- **Le bridge ne filtre plus le trafic du navigateur** et turnsolver ne le
  filtre pas non plus : seules l'adresse demandée et l'adresse finale sont
  contrôlées.
- **Le JavaScript d'une page sans écran de vérification n'est pas exécuté** par
  turnsolver 0.2 : le bridge répond `rendu_indisponible`.
- Un écran de vérification est confié au solver au lieu d'être refusé. Un widget
  posé dans une page de contenu reste une vérification humaine.
- `render_turnstile_test` et `FLARESOLVERR_ALLOWED_HOSTS` n'ont plus d'effet.

### Ajouté
- SDK 2.0 : `context.solver` (`render`, `render_capability`, `resolve_link`,
  `turnstile_token`, `addon_call`), `SolverError`, `ResolvedLink`,
  `TurnsolverResponse`. `context.renderer` y délègue.
- Service `turnsolver` dans Compose (profil `solver`) et
  `lab/turnsolver_test.sh`.

### Retiré
- Client FlareSolverr et proxy filtrant du navigateur.

## 0.9.0 — 2026-12-30 (candidate, image `sha-8e66c25`)

SDK `1.3` (les plugins 1.0 à 1.2 fonctionnent sans changement), aucune migration
de base. Étude et reprises de DDLArr : [docs/ETUDE-DDLARR.md](docs/ETUDE-DDLARR.md).

### Changements de comportement à connaître
- **Wikidata** complète ou remplace TMDB, sans clé, par défaut
  (`METADATA_WIKIDATA_ENABLED=false` pour le couper). Le Bridge joint donc
  `query.wikidata.org` avec l'identifiant de l'œuvre demandée.
- Des titres écrits autrement sont acceptés (apostrophe collée, trait d'union,
  « Rocky 2 » pour « Rocky II ») ; aucune ressemblance approximative.
- `year` est lu par la sortie Newznab (non annoncé).
- `SEARCH_BUDGET_SECONDS` borne la recherche entière, pas seulement chaque source.
- Le cache des métadonnées est reconstruit (nouveau format).

### Ajouté
- SDK 1.3 : `release_from_name`, `parse_release`, `parse_episode`, `parse_size`,
  `title_key` et les autres fonctions de nommage
  ([docs/PLUGINS-SDK13.md](docs/PLUGINS-SDK13.md)).
- `METADATA_BUDGET_SECONDS`, `WIKIDATA_USER_AGENT`, `WIKIDATA_URL`.

### Corrigé
- Une erreur TMDB empêchait le repli sur Cinemeta.
- Une exception hors de l'appel à une source faisait échouer toute la recherche.
- Deux remises simultanées du même lien appelaient deux fois la source.
- Des liens obtenus avant un rechargement pouvaient resservir pendant 5 min.
- « Blade Runner 2049 » sans année était lu comme un titre de 2049.

## 0.8.1 — 2026-12-30 (image `sha-565bd31`)

Version corrective de la 0.8.0. SDK `1.2` inchangé, aucune migration de base.
Bilan point par point : [docs/AUDIT-0.8.1.md](docs/AUDIT-0.8.1.md). La 0.8.0
publiée (`sha-3448c6c`) n'est ni réécrite ni retirée.

### Changements de comportement à connaître
- La console distingue cinq états du compte : identique (constaté), identique
  (déclaré), différent, constat périmé, inconnu. Une différence constatée
  l'emporte sur la déclaration et reste retenue après un redémarrage, jusqu'à un
  changement de clé, d'adresse de RDT, ou un nouveau constat.
- Un constat trop ancien (RDT ou AllDebrid injoignables) n'autorise plus de
  nouvelle remise.
- Stream : `Cache-Control: private` partout, `no-store` dès que la réponse
  porte des en-têtes, une adresse à paramètres ou un résultat partiel.
- Stream : les **valeurs** d'en-têtes sont contrôlées, pas seulement les noms.
  Nouveau réglage de profil `playback_headers` (vrai par défaut).
- Stream : plus de `.mkv` inventé. Sans nom ni type connu, aucun nom de fichier
  n'est annoncé et le lecteur est prévenu (`notWebReady`).
- Une remise ne remplace plus un fichier par un autre : la taille annoncée est
  signée dans le lien `/play`, et un lien sans nom n'est pas substitué.
- Un service de vérification humaine n'est jamais chargé par le navigateur ;
  la source est laissée dix minutes.
- AllDebrid : une erreur HTTP n'est jamais un succès, une réponse incohérente
  est refusée, et l'extension seule ne prouve plus qu'un fichier est une vidéo.

### Corrigé
- Appels en file envoyés après un 429 ; ancienne réponse effaçant un refus
  récent ; `Retry-After` raccourci ; relevés de compte simultanés.
- Déblocages différés sans demandeur poursuivis ; préparations non bornées ;
  liste d'hébergeurs périmée qui autorisait encore.
- Jeton révoqué pendant une résolution qui obtenait encore une redirection ou
  une réponse.
- Taille d'un pack publiée comme taille d'un épisode.
- Treize défauts trouvés par la revue indépendante de la candidate.

### Ajouté
- Banc `lab/players/` : vrais AIOStreams, MediaFlow et ffmpeg, médias
  synthétiques.

## 0.8.0 — 2026-12-30 (image `sha-3448c6c`)

Le Bridge devient un indexeur seul ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
D86 à D105). SDK `1.2` inchangé, aucune migration de base.

### Retiré
- Relais `/play`, cache disque des vidéos, limiteur de débit, intégration
  MediaFlow, outil Mac de mesure 4K.
- Réglages `STREAM_CACHE_*`, `MEDIAFLOW_URL`, `MEDIAFLOW_API_PASSWORD` : ignorés
  et signalés.

### Modifié
- Stream : adresse directe ou redirection ; en-têtes sans secret dans
  `behaviorHints.proxyHeaders` avec `notWebReady`. Une source à en-tête secret
  n'est plus proposée ([docs/STREAM.md](docs/STREAM.md)).
- Un seul client AllDebrid ; même clé, mêmes limites.
- Le flux des nouveautés n'interroge plus les sources réservées au Stream.
- **Lien virtuel et RDT** : il faut désormais que le compte AllDebrid de RDT
  soit constaté ou déclaré identique
  (`DEBRID_INSPECTION_SAME_ACCOUNT_AS_RDT`).
- Un refus de compte du Stream ne bloque plus la préqualification du Download.
- Adresses à paramètres et en-têtes de lecture : plus écrits dans la base.

### Ajouté
- `contrib/mac/DDL-Bridge-Remise.command` : vérifier ce qu'un manifeste remet.
- Exemples `example_stream` et `example_download`.
- `X-DDL-Stream-Error` sur `/play` quand la source retrouvée ne peut pas être
  remise.

### Corrigé
- En-têtes exigés par `resolve()` ou gardés après une redirection, non annoncés.
- Fichier d'un autre épisode proposé dans une release multi-épisodes.
- Versions illisibles occupant les places de la réponse.
- Adresse de débrideur révoquée redirigée telle quelle.
- Jeton et nom de fichier sous `/play/` visibles dans le journal.
- Banc : en-têtes à travers AIOStreams 2.39.3, remise sans transport.

## 0.7.0 — 2026-12-30 (image non publiée)

SDK **`1.2`** : trois capacités facultatives, `stream`, `download` et
`debrid_inspection`. Les plugins 1.0 et 1.1 fonctionnent sans changement. Aucune
migration de base.

### Ajouté
- Préqualification des fichiers par le noyau (`link/redirector` et `link/infos`
  d'AllDebrid) : `context.debrid`, candidats `kind="redirector"`, taille publiée
  à Sonarr/Radarr, remise à RDT sans déblocage
  ([docs/CONTRAT-PLUGINS-DEBRID.md](docs/CONTRAT-PLUGINS-DEBRID.md)).
  Désactivée par défaut (`compose.inspection.yaml`).
- `ddl-bridge inspect-check` : essai à blanc d'une instance, sans base ni RDT.
- Exemple `examples/providers/example_debrid` et essais de contrat
  `ddl_bridge.testing.debrid_contract`.
- Débrideur et hébergeurs de RDT Client découverts automatiquement, avec la
  version officielle actuelle (mode compatible) ou l'endpoint de capacités quand
  il existera ([docs/CAPACITES_RDT.md](docs/CAPACITES_RDT.md)). TorBox et
  Debrid-Link ne sont plus refusés.
- Stream AllDebrid : liens d'hébergeur débloqués à la lecture seulement, avec une
  clé propre au bridge ; cache disque par blocs pour les fichiers progressifs
  ([docs/STREAM.md](docs/STREAM.md), `compose.stream.yaml`). Désactivé par défaut.
- Console : pages « Stream » et capacités RDT.
- `contrib/mac/DDL-Bridge-4K-Test.command` et `lab/stream_test.sh`.

### Corrigé (audit indépendant de la 0.6.0)
- Réponses de RDT lues strictement : une tâche mal typée ou incohérente
  n'autorise plus de remise. Reconnexions regroupées, verrous libérés.
- Rendu : les clés d'essai Turnstile ne sont permises que sur des hôtes de
  recette ; une navigation hors des pages désignées est refusée.
- Publication : `test` ne peut plus reculer, une image publiée n'est plus
  réécrite.
- SDK : version mal formée ou trop récente refusée ; la session dérivée garde les
  limites HTTP ; deux hébergeurs distincts ne sont plus confondus ;
  `interaction_browser_hosts` n'invalide plus rien.

### À savoir avant de mettre à jour
- `RDT_DEBRID_PROVIDER` et `RDT_SUPPORTED_HOSTERS` deviennent un secours,
  utilisé seulement si la découverte ne dit rien. `RDT_DISCOVERY=off` redonne le
  comportement de la 0.6.0.
- Le bridge fait maintenant transiter des octets de média, mais seulement pour la
  lecture, et seulement si `STREAM_CACHE_ENABLED=true`.

### Retour à la version précédente
Retirer les variables `STREAM_*` et `RDT_DISCOVERY*` n'est pas nécessaire : une
version antérieure les ignore. Le volume `stream-cache` peut être supprimé ; il
ne contient rien à conserver.

## 0.6.0 — 2026-12-29 (image non publiée)

SDK inchangé (`1.1`) : aucun plugin à adapter.

### Ajouté
- Réglages d'instance facultatifs `render_pages`, `render_wait_seconds`,
  `render_turnstile_test` (guide FlareSolverr, retiré en 0.10.0).
- Exemple `examples/providers/recette_coquille` et essai de bout en bout
  `lab/recette_test.sh` (cinq faux sites, vrai FlareSolverr, double de RDT).
- Journal corrélé par édition : résolution, rendu et remise.

### Retour à la 0.5.0
La 0.5.0 refuse les trois nouveaux réglages : les retirer de `providers.yaml`
avant de revenir. Aucune migration de base.

### Corrigé pendant la revue de sécurité (rien de tout cela n'a été publié)
- Un widget Turnstile sans clé à côté d'un widget d'essai, un jeton non factice
  ou un autre captcha ne sont plus tolérés.
- Les segments `..;` et le double encodage ne sortent plus d'un préfixe.
- La console compte les pages désignées sans les afficher.

## 0.5.0 — version de test (2026-12-29)

Image `sha-eae918b`, digest
`sha256:7b696b4330d3ef5485ce04cc5f9a4df8d2230894204d6ec61e2c18600ef65796`.

### Retiré
- **Navigateur manuel embarqué** : image `-browser`, `manual-browser` et
  `manual-egress`, overlay `compose.manual-browser.yaml`, vue dans la console.
  La page « Validations » et l'ouverture de la page officielle restent.
- Service `egress` et commande `egress-proxy` du profil Compose `browser` : le
  filtre imposé à chaque rendu les remplaçait déjà.

### Avant de mettre à jour
- Si votre `compose.yml` a encore `manual-browser` ou `manual-egress`, retirez
  ces deux services ([docs/RECETTE.md](docs/RECETTE.md), étape 9) : l'image
  0.5.0 ne contient plus le code de `manual-egress`.
- Si vous utilisez le profil `browser`, retirez le service `egress`.
- Les variables `MANUAL_*` sont ignorées ; `interaction_browser_hosts` reste
  accepté dans `providers.yaml`, sans effet.

### Construction et essais
- Les tests tournent en parallèle, un processus par cœur.
- La publication ne mesure plus la couverture (la CI le fait à chaque demande de
  fusion) et ne construit plus qu'une image.

## 0.4.0 — 2026-12-29

### Ajouté
- **FlareSolverr existant** : domaines déduits des fournisseurs qui ont
  `allow_render`, état en console, commandes `ddl-bridge renderer-test` et
  `ddl-bridge render-check` (guide FlareSolverr, retiré en 0.10.0).
- **Filtre réseau du navigateur** : à chaque rendu, le bridge impose à
  FlareSolverr son propre proxy, limité aux domaines du fournisseur ; un résultat
  qui n'y est pas passé est jeté.
- **SDK 1.1** : `context.renderer`, `ProviderOperationError` et
  `OperationSignal`, `session_for_origin`, stade `details`, exemple
  `examples/providers/example_render` ([docs/PROVIDERS.md](docs/PROVIDERS.md)).
- **Langue des titres** : `DDL_SEARCH_LANGUAGE` (`fr-FR`), `search_language` par
  fournisseur ou par groupe, `TMDB_LANGUAGE`, replis de titre
  ([docs/LANGUES.md](docs/LANGUES.md)).
- Option de profil `default_ranking: neutral` : pas de classement par qualité.

### Changé
- `FLARESOLVERR_ALLOWED_HOSTS` n'est plus nécessaire : vide, chaque fournisseur
  garde ses domaines. Renseignée, elle restreint. Auparavant, vide interdisait
  tout rendu.
- Un rendu est limité aux domaines du fournisseur : une page intermédiaire sur
  un autre domaine demande de l'ajouter à `domains`, même si
  `FLARESOLVERR_ALLOWED_HOSTS` la nommait.
- Ajouter ou retirer `allow_render` ne retire plus les releases du fournisseur.
- `scripts/smoke.sh` : les contrôles de fuite de clés et d'erreurs ne pouvaient
  pas échouer ; ils le peuvent.
- `rollback.sh` relit chaque fournisseur, réglages et manifeste compris, avec
  l'image d'avant.
- Une page dont le rendu échoue donne `rendu_indisponible`, jamais « aucun
  résultat », sans pénaliser la source.
- Le cache des métadonnées et des recherches est séparé par langue ; il se
  reconstitue après la mise à jour. Aucune migration de base, GUID inchangés.
- Le navigateur manuel n'est plus dans le Compose d'exemple ; il reste
  facultatif.

### Compatibilité
- Les plugins SDK 1.0 fonctionnent sans changement.
- Une image antérieure refuse `search_language`, `groups` et un plugin déclarant
  `search_titles` : les retirer avant un retour arrière.

## 0.3.0 — 2026-12-29

### Ajouté
- **Demandes d'action humaine** : une source qui réclame une connexion ou une
  vérification le signale ; la console la liste et permet d'ouvrir la page,
  passer, annuler ou faire revérifier.
- **Navigateur Chromium manuel** (facultatif, image séparée
  `sha-<commit>-browser`, `compose.manual-browser.yaml`) : affiché dans la
  console, derrière un proxy limité aux hôtes déclarés.
- **Éditions équivalentes** (option de profil `equivalent_editions`) : une seule
  édition publiée quand plusieurs sont identiques.

### Changé
- **Remise à RDT Client** : une tâche ne reçoit jamais deux envois, même après
  une réponse perdue, un redémarrage ou un retour arrière. Un nouveau grab qui
  crée une autre tâche la sert.
- Nouvelles migrations de base 0008 à 0010.

### Corrigé à l'intégration
- Remise bloquée après une demande expirée ou un envoi ancien ; console figée si
  la configuration était rechargée pendant une action ; retour arrière qui
  ignorait des champs de `providers.yaml` ; clé du proxy lisible par le
  navigateur.

### Limite
- Valider un CAPTCHA dans ce navigateur ne débloque pas, en général, la source :
  ses cookies ne sont pas transmis au plugin.

## 0.2.3 — 2026-12-29

### Corrigé
- **Partage du délai de vérification** : chaque fournisseur a sa propre file.
  Des fournisseurs bloqués ne consomment plus le temps des autres, quel que soit
  leur nombre (l'audit : trois bloqués devant un sain, 0 résultat en 3 s).
- **Pagination** : la page annoncée passe à 50 pour que Sonarr et Radarr, qui
  s'arrêtent à la première page courte, en demandent davantage. Une version
  restée sans verdict revient à la page suivante. Une recherche relancée ne
  renvoie plus deux fois les mêmes versions à un client qui avance de `limit`.
- **Miroir** : une version dont le fournisseur principal l'a retirée pendant la
  vérification n'est plus émise (son NZB aurait répondu 404).
- **Appels** : des demandes simultanées pour la même version ne font qu'un appel
  à sa source.
- **Pause injustifiée** : attendre le quota réseau d'un domaine ne compte plus
  comme une panne de la source.
- **Refus passager** (débit limité, réseau, délai, 502, 504) : la version n'est
  plus tenue pour morte, le total n'est pas dit exact, et le verdict n'est gardé
  que 60 s (au lieu de 10 min pour une erreur réseau).
- **Stremio** : la réponse reste bornée à 30 versions utilisables d'un appel au
  suivant ; des versions mortes n'en prennent pas la place.
- **Remise** : un plugin lent à s'interrompre ne retient plus la réponse.

### Changé
- Vérification en parallèle : deux à la fois par fournisseur au plus, seize par
  demande ; les quotas réseau par domaine sont inchangés.
- `MAX_QUALIFY` (et les 30 groupes de Stremio) plafonne désormais **chaque
  fournisseur** et non la demande entière : au pire plus de vérifications avec
  plusieurs fournisseurs, jamais un fournisseur privé par un autre.
- Diagnostics : un bilan par fournisseur (versions, durées, attente du quota,
  état de la pause, causes) dans la dernière qualification et la console.

### À savoir
- Quand le délai coupe la première page, elle reste courte : elle ne contient que
  des versions vérifiées. Voir D49.
- Prowlarr garde les capacités d'un indexeur sept jours : après la mise à jour,
  modifier puis enregistrer l'indexeur, ou redémarrer Prowlarr, pour qu'il lise
  la nouvelle taille de page.
- Aucune migration de base ni de configuration.

## 0.2.2 — 2026-12-29

### Corrigé
- **Fournisseur bloqué** : quand d'autres sources attendent, une source n'a
  qu'une part du délai de vérification pour les versions qui ne donnent rien,
  à toutes les étapes. Un miroir bloqué ne fait plus perdre la version saine
  déjà vérifiée. Après trois dépassements, pause de 30 s ; ses verdicts connus
  restent servis.
- **Échec de liens** : il n'est plus compté comme une absence de résultat
  (`source_en_echec`, total annoncé non exact, réponse Stremio non mise en
  cache). Une remise tente la source même en pause pour échecs.
- **Cache** : une version jugée inutilisable par un diagnostic ne reste plus
  masquée dans les réponses gardées ; chaque demande a ses propres objets.
- **Scripts de mise à jour** : seule l'image du service visé change dans le
  fichier Compose ; la configuration obtenue est vérifiée avant tout arrêt ; un
  service qui n'est pas sain, ou une mise à jour interrompue, revient à l'image
  d'avant ; un terminal fermé n'arrête rien.
- **Pagination Newznab** : une page coupée dès la première vérification ne fait
  plus sauter de résultats à un client qui avance de `limit`.

### À savoir
- Avec plusieurs fournisseurs, un fournisseur plus lent que sa part est écarté
  d'une première recherche ; il obtient presque tout le délai une fois les
  autres connus.
- `update.sh` et `rollback.sh` ont besoin de `compose_image.py` à côté d'eux et
  refusent une image partagée par ancre YAML ou déclarée par fusion (`<<:`).
- Aucune migration de base ni de configuration.

## 0.2.1 — 2026-12-29

Correctifs de l'audit de la 0.2.0 : [AUDIT-POST-0.2.0.md](docs/AUDIT-POST-0.2.0.md).

## 0.2.0 — 2026-12-29

Cache par fournisseur, coupe-circuit et métriques ; profils détaillés et
classement ; console d'administration.

## 0.1.0

Première version : moteur unique, sorties Newznab et Stremio, remise RDT Client.
