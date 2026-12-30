# Ce qui est vérifié

> **Architecture cible du 30/12/2026 :** voir [ARCHITECTURE.md](ARCHITECTURE.md). Le Bridge
> ne transporte plus aucun média dans la cible ; les fonctions de proxy,
> cache vidéo et intégration directe MediaFlow de la candidate 0.7.0 sont
> historiques, en attente de retrait du code. Ne pas les activer.
> Les descriptions et tests historiques ne constituent pas une validation
> du futur parcours AIOStreams.

Trois niveaux, à ne pas confondre :

- **contrat** : tests contre des doubles écrits d'après le code amont ;
- **conteneurs** : vraies applications en conteneurs jetables, catalogue de démo ;
- **réel** : vrais fournisseurs, vrai débrideur, installation de l'utilisateur.
  **Aucun essai réel n'a été fait.**

| Critère | Niveau | Preuve |
|---|---|---|
| Même moteur pour Stremio et Newznab | contrat, conteneurs | `test_outputs.py`, `scripts/smoke.sh` |
| Prowlarr ajoute l'indexeur et le synchronise vers Sonarr et Radarr | conteneurs | `lab/setup.py` |
| Sonarr et Radarr envoient le NZB à RDT en `addfile` | conteneurs | banc : tâches de type DDL dans RDT |
| Liens remis à RDT une seule fois, y compris après redémarrage | contrat, conteneurs | `test_rdt.py`, banc (une remise par tâche) |
| 404 initial, 401/403, envoi incertain, tâche déjà alimentée, échéance | contrat | `test_rdt.py`, `test_review.py` |
| Aucune remise sur une simple recherche | contrat | `test_outputs.py` |
| Lecture via AIOStreams 2.39.3 : HEAD 200 puis GET Range 206 | conteneurs | banc |
| Éditions d'une même référence jamais mélangées | contrat | `test_audit.py` |
| Aucune remise sur une tâche douteuse (erreur, achevée, statut inconnu…) | contrat | `test_audit.py` |
| Pagination, recherche TMDB, filtres de profil appliqués au cache | contrat | `test_audit.py` |
| Page « Lien protégé » jamais contournée ; miroir libre retenu | contrat | `test_outputs.py`, `test_resolve.py` |
| HEAD vide puis 206, faux MP4, 416, 401 à 429, boucles | contrat | `test_resolve.py` |
| SSRF, rebinding, métadonnées cloud, lectures bornées | contrat | `test_net.py`, `test_review.py` |
| Fournisseurs JSON, HTTP/WebDAV, Internet Archive, distant, plugin externe | contrat | `test_providers.py` |
| Sans cache de lecture, le bridge ne transfère aucun média | contrat | `test_outputs.py`, sondes de 1 Kio |
| Image non root, lecture seule, démarrage sans secret | conteneurs | `scripts/smoke.sh`, CI |
| Cache de résolution et profils suivent la configuration, après redémarrage | contrat | `test_audit_00f212e.py` |
| Fichier d'une autre œuvre ou remplacé sous la même référence refusé | contrat | `test_audit_00f212e.py` |
| Média à en-tête secret lu à travers MediaFlow (bridge et AIOStreams) | conteneurs | `lab/setup.py`, `test_lab.py` |
| Expiration d'un verdict en cache ; fichier et épisode signés dans `/play` | contrat | `test_audit_bd8ec77.py` |
| Image étiquetée par son commit, labels OCI vérifiés | conteneurs | `scripts/image.sh` |
| Retour à `ca8ce07` sur une base migrée, puis nouvelle mise à jour | conteneurs (manuel) | 2026-12-28 |
| Cache par fournisseur, un seul appel simultané, migration depuis l'ancienne base | contrat | `test_provider_cache.py`, `test_resilience.py` |
| Coupe-circuit, `Retry-After`, métriques bornées | contrat | `test_resilience.py` |
| Parseur enrichi sans changer les identités | contrat | `test_parsing_details.py`, `parser_baseline.json` |
| Filtres et classement des profils, anciens profils inchangés | contrat | `test_profiles_advanced.py` |
| Console : authentification, CSRF, limites, masquage, profils | contrat | `test_admin.py` |
| Pages de la console, bureau et mobile | navigateur (manuel) | Chromium, données de démo, 2026-12-29 |
| Mise à jour depuis `270489f` puis retour arrière : GUID, releases, NZB, remises | local (manuel) | 2026-12-29, base écrite par `270489f` |
| Console servie par l'image, commit annoncé | conteneurs, CI | `scripts/smoke.sh` |
| Limites de profil après vérification des liens | contrat | `test_limits.py` |
| Diagnostic sans publication ni écriture | contrat | `test_diagnostic_isolation.py` |
| Verdicts antérieurs à une réinitialisation ignorés | contrat | `test_breaker_reset.py` |
| Sauvegarde, mise à jour, retour arrière (depuis `270489f` et `98e14d6`) | conteneurs (manuel) | `lab/rollback_test.sh`, 2026-12-29 |
| Image essayée avant publication, `:test` posé après relecture | CI | `publish.yml` |
| Domaines rendables, SDK de rendu, console | contrat | `test_renderer.py` |
| SDK 1.1 : registre et moteur réels, 422, sessions, cache, annulation, remise unique | contrat | `test_sdk_renderer.py` |
| Filtre du navigateur : hôtes, ports, rebinding, origine, fin de rendu | contrat | `test_render_proxy.py` |
| Isolation entre rendus : port neuf, connexions étrangères, adresse finale, page qui ne finit pas, secrets d'URL, arrêt | contrat | `test_render_isolation.py` |
| Vrai FlareSolverr 3.5.2 : filtre traversé, rendu jusqu'à Newznab, `render-check`, page qui tente de sortir de ses domaines, panne et reprise | conteneurs, CI | `lab/flaresolverr_test.sh` |
| Langues, groupes, replis, cache par langue, identités inchangées | contrat | `test_language.py` |
| Mise à jour depuis `c3677b4` (0.3.0) puis retour arrière : GUID, NZB, remises | conteneurs (manuel) | `lab/rollback_test.sh c3677b4`, 2026-12-29 |
| Prowlarr, Sonarr, Radarr, RDT Client, AIOStreams avec la 0.4.0 | conteneurs (manuel) | `lab/run_lab.sh`, 2026-12-29 |
| Pages désignées, attente, clé Turnstile d'essai, vrais widgets toujours refusés | contrat | `test_render_policy.py` |
| Cinq faux sites : dédoublonnage, raisons d'échec, réponse perdue, redémarrage, quota | contrat, navigateur **simulé** | `test_recette.py` |
| Même chose avec un vrai FlareSolverr 3.5.2 (29 rendus), RDT **simulé**, Turnstile **simulé** | conteneurs (manuel) | `lab/recette_test.sh`, 2026-12-29 |
| Widget Turnstile réel à clé d'essai exécuté par FlareSolverr, hors filtre du bridge | navigateur (manuel) | FlareSolverr seul, 2026-12-29 |

| Découverte du débrideur, natif et compatible, pannes distinctes | contrat, conteneurs (double) | `test_capabilities.py`, `lab/recette_test.sh` |
| Stream AllDebrid : rien débloqué avant la lecture, aucune tâche RDT | contrat, conteneurs (double) | `test_stream.py`, `lab/stream_test.sh` |
| Cache disque : plages, sauts, redémarrage, disque plein, identité | contrat, conteneurs (fichier synthétique) | `test_stream_cache.py`, `test_review_070.py`, `lab/stream_test.sh` |
| Outil Mac contre un bridge servi, sans trousseau ni VLC | contrat (Linux) | `test_stream_cache.py` |

## 0.7.0 : préqualification des débrideurs (SDK 1.2)

Tout est **simulé** : faux AllDebrid, faux RDT Client, données synthétiques.
Aucun compte, aucun lien réel, aucun téléchargement.

| Point | Nature | Preuve |
|---|---|---|
| Service, portées, délais, annulations | contrat | `test_debrid_inspection.py` |
| Recherche, NZB, remise unique, Stream sans tâche RDT, autorisations, cloisonnement, débit, 41 occurrences / 33 pages / 8 épisodes | contrat de bout en bout | `test_debrid_wiring.py` |
| Essais remis aux plugins, plugin direct SDK 1.0 inchangé | contrat | `test_debrid_contract.py` |
| `link/redirector` et `link/infos` sur le vrai AllDebrid | **non vérifié** | — |
| Lien virtuel accepté et débridé par le vrai RDT Client | **non vérifié** (rapporté par la recette de l'utilisateur avec son plugin) | — |

Revue indépendante du 2026-12-30 : ni fuite de clé, ni SSRF, ni double remise
relevés ; défauts corrigés avec un essai qui échoue d'abord. Laissés en l'état :
le NZB répond encore 410 (et non 503) quand la vérification est momentanément
impossible, comme pour tout autre empêchement ; la lecture Stremio répond 404
dans le même cas.

## 0.7.0 : sources et usages

| Source | Stream | Download | Résolution requise | Compte requis | Formats | Test simulé | Test réel | Limite connue |
|---|---|---|---|---|---|---|---|---|
| Catalogue JSON (`json_catalog`) | oui : direct, ou hébergeur par AllDebrid | oui : liens d'hébergeur | selon le lien | AllDebrid pour les hébergeurs en Stream | MKV, MP4, HLS | oui | non | contenu du catalogue |
| Index HTTP / WebDAV (`http_index`) | oui : direct | seulement d'éventuels liens d'hébergeur | non | celui du serveur | MKV, MP4, HLS | oui | non | source à en-têtes : MediaFlow, sans cache |
| Internet Archive (`internet_archive`) | oui : direct | non | non | non | MP4, MKV selon l'objet | oui | non | — |
| API distante (`remote_http`) | selon ses réponses | selon ses réponses | selon ses réponses | selon l'API | selon l'API | oui | non | — |
| Plugins externes (`recherche_ddl`, Loadix, FS24…) | inchangé | inchangé | inconnu | inconnu | inconnu | non | non | ni modifiés ni évalués |

Une source ne devient « Stream seul » ou « Download seul » que si son plugin le
déclare (SDK 1.2) ; sinon elle sert les deux, comme avant.

## 0.7.0 : mesures de lecture

| Parcours | Première image | Saut 80 % | Retour 25 % | Second saut 80 % | Octets amont | Cache | Interruptions | Transcodage |
|---|---|---|---|---|---|---|---|---|
| **Simulé** : image du bridge, faux CDN sur la même machine, fichier synthétique de 400 Mio (`lab/stream_test.sh`), lectures de 8 Mio | début du fichier : 0,04 s (aucune image décodée) | 0,04 s | 0,07 s | 0,02 s | non relevés | second saut entièrement servi du cache, conservé après redémarrage | sans objet (pas de lecteur) | aucun |
| Mac → bridge → source réelle, 4K | non mesuré | non mesuré | non mesuré | non mesuré | non mesuré | — | non mesuré | aucun dans le bridge |
| Lecteur → AIOStreams → bridge, 4K | non mesuré | non mesuré | non mesuré | non mesuré | non mesuré | — | non mesuré | aucun dans le bridge |

La 0.6.0 n'a été essayée ni avec le plugin `recherche_ddl`, ni sur un domaine
HTTPS public, ni avec le vrai RDT Client ou un débrideur.

L'évolution du 2026-12-29 n'a été essayée ni sur de vrais fournisseurs, ni
avec un vrai débrideur ou lecteur Stremio, ni sur l'installation de
l'utilisateur.

## Limites restantes par intégration

**Débrideurs (AllDebrid, Real-Debrid)**
- Aucun jeton sur le banc : la chaîne s'arrête à « Queued for downloading ».
  Le téléchargement et l'import par les Arr n'ont pas été observés.

**RDT Client**
- Vérifié avec la 2.0.147 seulement ; la version déployée chez vous ne l'a pas été.
- Les liens ne partent que sur le statut exact « Waiting for links ». Une
  version qui le formulerait autrement ne recevrait rien.
- Entre la dernière lecture et l'envoi, la tâche peut encore changer : RDT
  n'offre pas d'envoi conditionnel. Il refuse de lui-même une tâche achevée ou
  déjà alimentée, pas une tâche en erreur.
- Un « Retry » manuel recrée une tâche que le bridge ne réalimente pas
  (`tache_remplacee_apres_envoi` si elle est encore suivie). Relancer le grab.

**Prowlarr, Sonarr, Radarr**
- Vérifiés avec Sintel et un épisode de Pioneer One, pas avec un pack de saison.
- Le total Newznab est une estimation haute tant que toutes les versions n'ont
  pas été vérifiées. Quand beaucoup de versions sont mortes, une page peut être
  plus courte que demandé ; la suivante reprend là où elle s'est arrêtée, mais
  un client qui s'arrête à la première page courte ne verra pas la suite avant
  la recherche suivante.
- Une page lointaine demandée sans les précédentes peut être incomplète.
- Le flux des nouveautés porte sur les 500 dernières releases connues.
- La recherche par `tmdbid` n'est annoncée qu'avec une clé TMDB.

**Identité des fichiers**
- Elle repose sur le nom et la taille. Un fichier au nom sans indice, ou un
  remplacement de même taille sous le même nom, ne se voit pas. Détail :
  [AUDIT-00f212e.md](AUDIT-00f212e.md#limites-restantes).

**AIOStreams et Stremio**
- Vérifié via AIOStreams 2.39.3, pas sur un lecteur.
- Une URL directe déjà remise à un lecteur reste utilisable après un changement
  de profil : seuls les liens qui repassent par le bridge (`/play`) sont
  refiltrés.

**Fournisseurs**
- Internet Archive et Cinemeta ont été essayés en réel le 2026-12-29 (fiches
  seulement, voir [LANGUES.md](LANGUES.md#essai-réel-archiveorg-29-décembre-2026)) ;
  les autres sources et TMDB ne le sont que contre des doubles. Aucun adaptateur
  de site DDL n'est livré, et le plugin externe FS24 n'a pas été essayé.
- Un nom de fichier opaque ne permet pas de vérifier l'édition : le fournisseur
  en répond seul. Un plugin ou un fournisseur distant doit filtrer ses liens sur
  l'édition entière (voir [PROVIDERS.md](PROVIDERS.md)).

**MediaFlow** : essayé avec un média synthétique en HTTP simple, pas en HLS ni
derrière un reverse proxy.

**FlareSolverr** : essayé avec la 3.5.2 et des pages synthétiques, pas sur un
site réel ni avec votre instance. La boucle locale de son conteneur, les
adresses `169.254` écrites telles quelles et l'UDP de WebRTC échappent au filtre
(voir [FLARESOLVERR.md](FLARESOLVERR.md#ce-que-le-filtre-ne-couvre-pas)). Un
refus que seul le navigateur voit (403 sans marque dans la page) n'est pas
reconnu.

**Plate-forme** : Linux amd64 uniquement.
