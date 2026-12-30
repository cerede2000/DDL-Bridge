# Prompt Claude — DDL Bridge : recentrage définitif et livraison consolidée

## 0. Directive prioritaire du mainteneur

Tu maintiens le noyau de DDL Bridge : **un indexeur intelligent multisource,
extensible par plugins, qui fournit des liens exploitables à des clients
externes**.

Le mainteneur a approuvé le 30 décembre 2026 la nouvelle
[architecture de référence](ARCHITECTURE.md). Elle prévaut sur toutes les
demandes précédentes relatives au proxy média, au cache vidéo 4K, au
préchargement, au transport des flux et à l'intégration directe de MediaFlow.
La décision D72 est annulée.

Ne recommence pas le projet. Conserve les évolutions utiles : SDK 1.2,
préqualification centralisée, découverte RDT, renderer central, indépendance
Stream/Download et corrections AUD-01 à AUD-11. Ne modifie pas les plugins
réels : leurs agents les migreront après stabilisation du SDK.

## 1. Références et audit de départ

- Dépôt : https://github.com/cerede2000/DDL-Bridge
- PR noyau en cours : https://github.com/cerede2000/DDL-Bridge/pull/3
- Branche documentaire à reprendre :
  `docs/architecture-reference-indexeur-seul`.
  https://github.com/cerede2000/DDL-Bridge/tree/docs/architecture-reference-indexeur-seul
- Architecture à lire : https://github.com/cerede2000/DDL-Bridge/blob/docs/architecture-reference-indexeur-seul/docs/ARCHITECTURE.md
- Base documentaire examinée :
  `3179c23565f7bfbe484a7c97fda8062d4f40d813`, Bridge 0.7.0, SDK 1.2.
- Le socle `b02c25c915d7e3c778f1ae58a79fe82e63309c3b` est déjà intégré :
  ne le cherry-pick pas une seconde fois.
- La PR annonce une image historique de recette `:sha-92cdd04`.
  Ne suppose pas qu'elle est déployée ni qu'elle correspond au HEAD actuel.
- Vérifie le HEAD effectif, les branches, les modifications d'autres agents,
  les travaux déjà intégrés et les images vérifiables. Récupère le seul commit
  documentaire de cette branche, après examen des conflits. Préserve les
  autres travaux et n'écrase jamais un historique concurrent.

Lis impérativement `CLAUDE.md`, `README.md`, `docs/ARCHITECTURE.md`,
`docs/DECISIONS.md`, `docs/STREAM.md`, `docs/RESUME.md`,
`docs/PROGRESS.md`, `docs/CONTRAT-PLUGINS-DEBRID.md`,
`docs/CAPACITES_RDT.md`, `docs/PROVIDERS.md`, `docs/INTEGRATIONS.md`
et `docs/AUDIT-a15601d.md`.

Cartographie le code effectif : SDK (contrats, manifeste, contexte),
registre, moteur de recherche et caches, qualification et réseau,
`api/stremio.py`, `api/newznab.py`, services et profils, RDT, FlareSolverr,
débrideurs, modules Stream/cache, configuration Compose, tests et workflows
de publication. Exécute les tests de référence avant modification.
Ne fabrique ni noms d'API ni capacités de produit.

## 2. Architecture et responsabilités

Deux parcours, un seul moteur :

- Download : Sonarr/Radarr → Prowlarr → Newznab DDL Bridge ; création de la
  tâche par le client Arr via le protocole existant, remise de liens
  corrélée → RDT Client → source → fichier final.
- Stream : Stremio → AIOStreams → addon Stremio privé DDL Bridge ;
  remise de sources qualifiées → AIOStreams/lecteur, proxy externe éventuel →
  source.

Le trajet des octets vidéo exclut totalement DDL Bridge. Le Bridge ne
télécharge, ne stocke, ne relaie et ne transcode aucun média. Il produit
uniquement métadonnées, JSON, petits NZB de liaison, liens, éventuelles
redirections contrôlées et vérifications de métadonnées bornées.

Le plugin ne contient que les particularités de la source : requêtes,
navigation autorisée, parsing, identités de fiche et d'édition, liens
candidats et validation métier. Les fonctions communes appartiennent
toujours au noyau, exposées au travers du SDK public lorsque nécessaire.

## 3. Services communs et SDK

Réutilise les services existants plutôt que créer des mécanismes parallèles :

- HTTP central, politique réseau, contrôle des domaines et destinations ;
- sessions applicatives officielles isolées par instance, compte et origine ;
- renderer central FlareSolverr, accessible avant l'existence d'un candidat ;
- service des débrideurs, inspection et résolution officielle autorisée ;
- délais, quotas, concurrence, Retry-After, annulation et rotation des secrets ;
- identification, classement, déduplication, caches et diagnostics.

Respecte les restrictions par instance, profil, compte, origine et
génération de configuration. Le plugin ne choisit pas un compte arbitraire
et ne reçoit aucune clé de débrideur. L'absence de capacité ou de permission
doit produire un motif explicite.

HTTP direct pour les API et pages ordinaires. Rendu uniquement si une page
publique autorisée a besoin de JavaScript. Respecte les réglages existants
et les garanties réseau réellement vérifiées. Aucune automatisation de
CAPTCHA, contrôle d'accès ou récupération/rejeu de jetons de vérification.
Une interaction humaine suspend uniquement l'opération concernée ; les
autres sources et miroirs admissibles continuent.

Préserve les anciens constructeurs et plugins SDK 1.0/1.1, ainsi que les
symboles du SDK 1.2 déjà intégrés. N'ajoute une évolution de version que si
le contrat le justifie. Documente la différence entre compatibilité des
imports, capacités effectives et version minimale du manifeste.

## 4. Service commun des débrideurs

Conserve `context.debrid`, les inspections de métadonnées et le chemin
déclaratif déjà intégré ; une préqualification peut intervenir avant
publication d'une release. Les plugins ne doivent pas perdre une édition
faute de disposer des métadonnées avant leur filtre.

Un seul mécanisme commun d'adaptateurs d'API officielles, de validation
et de gestion des comptes, et des opérations distinctes d'inspection
et de remise d'une référence utilisable. Ne crée pas de deuxième client
AllDebrid réservé au Stream. Si des comptes différents sont nécessaires,
isole les politiques et secrets tout en mutualisant l'adaptateur.

Pour Download, conserver RDT comme responsable du téléchargement et du
traitement final compatible avec son contrat. Pas de double débridage.
Ne jamais présumer qu'une référence virtuelle est valide pour un autre
compte ou une autre origine. Si la compatibilité n'est pas démontrée,
refuser avec motif. Aucun appel de débridage final inutile pendant search.

Pour Stream, lorsque l'URL de lecture doit être obtenue via le débrideur,
utiliser exclusivement les opérations officielles autorisées du service
commun. Respecter l'intention et la durée de vie du lien, ne pas lancer
de résolution de masse ni créer de tâche RDT. Si le client sait traiter
une référence brute, ne l'envoyer comme telle que si cette capacité est
démontrée et contractuellement appropriée ; jamais l'annoncer comme
vidéo directe sans preuve. Sinon ne proposer que les URL réellement
utilisables ou écarter avec motif. Ne pas développer un proxy pour
combler un manque du client.

Conserver l'identité d'une édition, les miroirs et parties, et distinguer
hôte pris en charge, compte autorisé, fichier trouvé, fichier sélectionné
et remise effectuée. Aucun nom de site ou contenu de recette en dur
dans le noyau.

## 5. Capacité par plugin, résultat et sortie

Réutilise les capacités `stream` et `download` du SDK 1.2.

- Plugin Stream seul : jamais lancé pour une demande Download.
- Plugin Download seul : jamais lancé pour une demande Stream.
- Plugin mixte : un seul plugin, pas deux implémentations.
- Ancien plugin sans déclaration explicite : conserver la compatibilité
  documentée, mais qualifier selon les capacités réelles du lien.

La capacité du plugin est seulement la borne supérieure. Distingue au
niveau du candidat/de la résolution les fichiers HTTP directs, HLS,
références d'hébergeurs, pages intermédiaires, archives/parties,
actions humaines, expiration, format inconnu ou indisponible.

Vérifie que la typologie, les en-têtes, la taille et la condition réelle
d'accès arrivent jusqu'au consommateur adapté. Une URL HTML, une archive
ou un lien brut non résolu ne doit pas être publié comme vidéo jouable.

## 6. Recherche, identité, caches et diagnostics

Préserve le moteur unique, les recherches par titres/langues, les
identifiants IMDb/TMDB, la saison, l'épisode, les éditions et les GUID
existants. Ne déduis pas les métadonnées à partir de valeurs inventées.
La préqualification intervient avant les filtres de taille si nécessaire.
Le dernier contrôle de remise revalide l'édition.

Examine `provider_key`, `inspection_key`, le cache des résolutions, les
empreintes de profil et les couloirs single-flight.

Les métadonnées neutres peuvent être partagées. Les résultats dépendants
de l'usage, du profil, du compte, de la génération de clé, de la langue,
de la source ou de la politique doivent être cloisonnés. Aucun mélange
de droits ou d'états négatifs entre les deux parcours. Ne change pas les
identités de releases pour cette raison. Invalide les constats expirés
et ceux devenus obsolètes après un changement de configuration.

Propage les erreurs typées, résultats partiels et motifs d'écartement.
Aucune mise en cache durable d'une panne, d'un blocage humain ou d'un 429
comme une recherche vide. Ne journalise ni URL privée, ni cookie, clé,
jeton ou corps distant sensible. Le diagnostic reste à blanc, distinct
de l'état opérationnel.

## 7. Stream : délivrer les sources à AIOStreams

Ne transforme pas le Bridge en serveur vidéo.

Définis le profil/jeton privé consacré à AIOStreams en réutilisant les
conventions existantes. Le consommateur doit recevoir, selon le contrat
établi et les données vérifiées :

- URL source exploitable, HTTP ou HLS ;
- titre, identité, saison/épisode, qualité, langue, titre de release ;
- nom du fichier, taille connue, durée de validité ;
- en-têtes de lecture strictement autorisés.

Pour les en-têtes, exploite le contrat officiel Stremio :
`stream.url`, `behaviorHints.proxyHeaders.request` et
`behaviorHints.notWebReady: true` lorsque ces en-têtes sont présents.
Vérifie que les types et valeurs sérialisés sont compatibles. Le champ
d'en-têtes d'un Candidate n'est pas automatiquement transmissible :
liste restrictive, validation de l'origine et des valeurs, aucun cookie
de session, Authorization, clé ou jeton de vérification. Si l'accès est
impossible sans secret non transférable, rends la source indisponible.

Une URL privée temporaire ne peut être remise qu'au destinataire
explicitement autorisé. Vérifie son échéance et les restrictions de
compte/IP/origine. N'introduis pas un renvoi vers un nom Docker que le
consommateur ne peut pas résoudre.

Examine `_playable()`, `_stream()`, `group_streams()`,
`_accept_stream()` et les règles de qualification. Centralise la
décision d'éligibilité pour qu'un flux qualifié ne disparaisse pas
silencieusement à la sérialisation. Aucun appel MediaFlow côté Bridge.
Si une redirection contrôlée est conservée pour une URL différée, prouve
sa compatibilité avec le client et ses en-têtes ; elle ne doit renvoyer
aucun octet média.

### Vérification AIOStreams

Références :

- https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/api/responses/stream.md
- https://github.com/Viren070/AIOStreams
- https://github.com/Viren070/AIOStreams/blob/b175392801ec377ccb700cb2c397e39575f8c048/packages/core/src/proxy/builtin.ts
- https://github.com/Viren070/AIOStreams/blob/b175392801ec377ccb700cb2c397e39575f8c048/packages/core/src/proxy/mediaflow.ts
- https://github.com/Viren070/AIOStreams/blob/b175392801ec377ccb700cb2c397e39575f8c048/packages/core/src/proxy/base.ts

Vérifie la version réellement utilisée, pas seulement ces sources
épinglées. Détermine par lecture du code et tests contrôlés si les
en-têtes d'un addon tiers sont conservés par le parseur, l'agrégation et
le proxy éventuel ; s'ils s'appliquent correctement aux manifestes HLS,
sous-playlists, segments et pistes ; si le proxy peut être limité aux
sources qui le nécessitent ; si une référence d'hébergeur reçue est
réellement exploitable.

Ne présume pas que les adaptateurs de proxy démontrent tout le parcours.
Fournis les réglages AIOStreams réellement vérifiés et les limites.
Une évolution éventuelle d'AIOStreams est traitée séparément.

## 8. Retrait du transport média historique

La 0.7.0 contient des fonctions développées sous une demande désormais
annulée. Inventorie au minimum :

- `src/ddl_bridge/stream/`, `BlockCache`, `Meter` lié au transport,
  `StreamUnlocker`, cache de blocs et fonctions de service média ;
- les appels `serve_cached`, `/play/`, le relais des requêtes Range,
  `integrations/mediaflow.py`, la génération directe d'URL MediaFlow ;
- `compose.stream.yaml`, variables `STREAM_CACHE_*`, `STREAM_ALLDEBRID_*`
  et `MEDIAFLOW_*`, portail admin, outils Mac, tests et workflows.

Distingue les parties de résolution de liens réutilisables des parties
de transport interdites. Mutualise les premières, retire les secondes
du chemin opérationnel et nettoie les dépendances inutiles.

Le cache 4K, le proxy vidéo, le relais HLS, les seeks et le préchargement
ne doivent plus être activables par un réglage. MediaFlow reste une
brique externe à Bridge, éventuellement configurée dans AIOStreams.
Une variable obsolète doit être ignorée avec diagnostic ou refusée
explicitement ; documente la stratégie et teste-la. Préserve l'historique
Git, les points de retour et les données. Ne supprime aucun volume,
fichier utilisateur ou secret d'un autre service.

Ne conserve pas D72 comme exception. Supersède les décisions de cache
vidéo associées. Mets à jour la configuration, les docs, le changelog
et les diagnostics de la révision réellement livrée.

## 9. RDT Client — chemin Download indépendant

Conserve la découverte automatique du débrideur et des hébergeurs
effectivement disponibles. Vérifie le statut réel des PR upstream
#1097 et #1100, sans en faire une dépendance obligatoire.

- Mode natif si la version active fournit l'API nécessaire.
- Mode compatible si elle ne l'expose pas, en distinguant absence réelle,
  authentification, limitation, panne ou réponse invalide.
- Tous les débrideurs pris en charge par RDT doivent être traités,
  y compris les cas sans capacité de téléchargement direct/discovery.
- Aucun débrideur supposé, aucune clé de débrideur extraite de RDT.
- Réutiliser la session ou le mécanisme officiel de RDT ; ses clés
  configurées restent dans RDT. Les réglages statiques ne sont qu'un
  secours explicite de migration, pas la source de vérité cible.
- Ne pas supposer que liste publique, santé de l'hébergeur, compte et
  quota disponible sont équivalents.

Conserve Newznab, le NZB de liaison signé, les catégories Arr, l'attente
de la tâche créée côté RDT et la remise idempotente. Une réponse perdue
ne justifie pas un deuxième envoi. Réconcilie l'état incertain avant
toute nouvelle remise ; ignore les reprises tardives après annulation,
expiration ou acceptation. Un miroir admissible ne crée pas une seconde
tâche. Aucun Stream ne crée de tâche RDT.

## 10. Les plugins réels restent hors périmètre

Ne modifie pas Recherche DDL, Loadix, FS24, AnimeVOST ou les autres
plugins réels. Inspecter leurs contrats et besoins existants est permis
pour vérifier la compatibilité, sans modifier leurs dépôts.

Fournis des plugins synthétiques minimaux de démonstration et le contrat
SDK à transmettre aux agents : imports exacts, signatures, modèles,
manifestes, exemples d'instance, autorisations, erreurs, délais,
expiration, cache, accès renderer et débrideur, migration depuis 1.0/1.1.

Ne documente un réglage comme opérationnel que s'il existe effectivement
dans la révision livrée.

## 11. Recette et revue finale

Commence par les tests de référence. Effectue les changements par lots
cohérents, avec tests et commits, en conservant les travaux concurrents.

Matrice minimale :

- plugins SDK 1.0/1.1/1.2 ; Stream seul, Download seul, mixte, legacy ;
- JSON direct sans renderer ; page JavaScript autorisée, refus réseau,
  service inaccessible et expiration ; interaction humaine non automatisée ;
- inspection et résultat typé avant publication, sources directes sans
  appel débrideur, quotas, Retry-After, expiration et isolation compte ;
- cas synthétique 41 occurrences / 33 références, une édition qualifiée,
  refus, ambiguïté et miroir admissible ; aucune remise réelle ;
- identité du film/série/saison/épisode ; vérifier aussi les anciennes
  régressions d'homonymes et titres multisaisons par fixtures ;
- HTTP, HLS, en-têtes autorisés et interdits, URL expirée, archives ;
- profil AIOStreams sans MediaFlow ni cache côté Bridge ; preuve que
  toute lecture est hors Bridge, même si une variable historique existe ;
- RDT double en mode natif et compatible, catégorie attendue, réponse
  incertaine, annulation, un seul POST simulé, Stream sans tâche RDT ;
- isolation du cache et des recherches concurrentes, absence de secrets
  dans les journaux et sorties non autorisées ;
- diagnostics, reload, anciennes configurations, retour arrière non
  destructif, CI et publication immuable.

Utilise uniquement des données synthétiques, des doubles d'API et,
pour les validations de lecture, des médias de test autorisés. Ne rejoue
aucune URL, tâche ni livraison du lab historique. Aucun téléchargement
réel ni nouvelle tâche RDT pendant la recette automatisée.

Relis et vérifie AUD-01 à AUD-11 individuellement à partir de l'audit
existant, puis effectue une revue indépendante du code et de
l'architecture. Si une anomalie est identifiée, corrige-la et relance
les essais concernés puis les régressions nécessaires. Vérifie que le
retrait du transport ne réintroduit aucune des régressions précédentes.

Exécute si disponible : uv lock --check, uv sync --frozen, Ruff, format,
Mypy, pytest complet avec couverture et images de recette en lab isolé.
Si une vérification est impossible, précise pourquoi, ce qui a été fait
et ce qui reste à jouer. Ne revendique pas un test réel AIOStreams,
VLC, AllDebrid ou RDT non exécuté.

## 12. Livrables

- Diagnostic initial et liste des changements réalisés.
- Diff et commits exacts, version du moteur et SDK effectifs.
- Contrat SDK final à remettre aux agents plugins.
- Documentation d'architecture, intégrations, profils, configuration,
  changelog, état de recette et retour arrière, cohérents avec le code.
- Configuration cible AIOStreams et test de remise depuis un client
  autorisé, sans secret exposé et sans RDT.
- Tableau de validation AUD-01 à AUD-11 et tests exécutés avec résultats.
- Liste des fonctions de transport retirées et des anciens réglages
  dépréciés, preuve d'absence de chemin média dans Bridge.
- Limites résiduelles et procédure de validation réelle si le lab
  n'est pas accessible.

Travaille sur une branche dédiée ou la branche noyau en cours après
vérification des modifications concurrentes. Aucune fusion sur main,
aucune publication de tag/image ni aucun déploiement serveur sans
accord explicite du mainteneur.

**Critère de livraison : DDL Bridge recherche, identifie, qualifie et
fournit les liens via le SDK et les sorties existantes. Les fonctions
communes appartiennent au moteur. RDT Client télécharge, AIOStreams
et le lecteur transportent et lisent. DDL Bridge ne transporte jamais
de média.**
