# Architecture de référence — DDL Bridge, indexeur multisource

**Décision approuvée par le mainteneur le 30 décembre 2026.**

Cette spécification définit la **cible obligatoire** du projet. Elle remplace
toute demande antérieure de cache vidéo 4K, de relais de flux, de proxy média
ou d'intégration directe de MediaFlow. Les fonctionnalités de la candidate
0.7.0 ne sont pas automatiquement conformes à cette cible.

**État : appliquée par la 0.8.0, consolidée par la 0.8.1 (branche noyau, non
fusionnée).** Ce qui reste non vérifié est listé dans
[VALIDATION.md](VALIDATION.md) ; décisions d'application D94 à D117.

Branche de référence documentaire : `docs/architecture-reference-indexeur-seul`,
issue de la tête de la PR [#3](https://github.com/cerede2000/DDL-Bridge/pull/3)
`3179c23565f7bfbe484a7c97fda8062d4f40d813` (0.7.0, SDK 1.2).
Le socle SDK `b02c25c915d7e3c778f1ae58a79fe82e63309c3b` est déjà intégré
à cette PR. La décision présente ne livre pas de changement de code,
de configuration active, de version de SDK, d'image ou de déploiement.

## 1. Mission et invariants

DDL Bridge est un indexeur intelligent Docker, multisource et extensible par
plugins. Il recherche des contenus autorisés, identifie et qualifie des éditions
et fournit à des clients externes les références, métadonnées et conditions
d'accès nécessaires à leur consommation.

1. Un seul registre, un seul moteur de recherche, un SDK public et une chaîne
   commune de qualification. Ne pas dupliquer ces fonctions par sortie.
2. Deux parcours fonctionnels séparés : Download (Newznab/Prowlarr/RDT Client)
   et Stream (addon Stremio privé pour AIOStreams ou client compatible).
3. Toutes les fonctions génériques réutilisables par plusieurs plugins sont
   propriété du noyau ; les plugins implémentent les particularités de leurs
   sources, pas des infrastructures parallèles.
4. Le Bridge **ne transporte jamais de média**. Il ne télécharge ni ne stocke
   le fichier final ; il n'est pas un proxy HTTP/HLS, serveur vidéo, cache de
   blocs, transcodeur, gestionnaire de segments ou de préchargement. Aucune
   option ne peut réactiver ces fonctions dans la cible.
5. Le Bridge peut fournir JSON, métadonnées, petits NZB de liaison,
   redirections contrôlées et effectuer des vérifications bornées de
   métadonnées (par exemple HEAD ou lecture d'un manifeste de taille limitée).
   Il ne relaie aucune plage vidéo et ne lit pas un fichier média entier.
6. Le service solver (turnsolver) est le seul point d'entrée pour le rendu
   JavaScript, la résolution de liens protégés et les challenges (D129). Les
   plugins y accèdent par le SDK ; aucun ne lance de navigateur ni ne résout de
   CAPTCHA lui-même. Seuls les comptes, sources, API officielles et destinations
   autorisés sont éligibles. Un blocage restant est un diagnostic explicite.
7. Compatibilité des anciens plugins et stabilité des identifiants, GUID,
   références et remises RDT. Les résultats opérationnels restent distincts
   des diagnostics à blanc. Aucun secret dans les journaux ou sorties publiques.
8. Aucun déploiement, publication d'image ou fusion sur main sans accord.
   Les mécanismes de rollback ne doivent pas recréer une tâche déjà remise.

## 2. Séparer le plan de contrôle du trajet des médias

### Recherche, qualification et remise (plan de contrôle)

```mermaid
flowchart LR
  ARR[Sonarr / Radarr] --> P[Prowlarr]
  P -->|Newznab| B[DDL Bridge]
  ST[Stremio / lecteur] --> AIO[AIOStreams]
  AIO -->|addon Stremio privé| B
  subgraph C[Services du noyau]
    Q[Recherche et identité]
    R[Qualification et règles de sortie]
    DB[Cache de métadonnées]
    SDK[SDK public]
    Q --> R
    Q <--> DB
    R <--> SDK
  end
  B --> C
  SDK <--> PL[Plugins de sources]
  R -->|API officielles autorisées| AD[Débrideurs configurés]
  SDK -->|solver autorisé| TS[turnsolver]
  R -->|remise de liens / tâche corrélée| RDT[RDT Client]
  R -->|URL et conditions d'accès| AIO
```

Le parcours Download conserve le NZB de liaison existant : l'application Arr
obtient le résultat par Prowlarr, crée sa tâche par le protocole compatible
SABnzbd, et le Bridge réconcilie la tâche avant la remise des liens à RDT.
La source de la tâche, sa catégorie et la remise idempotente restent inchangées.

### Trajet des octets

```mermaid
flowchart LR
  H[Source média autorisée] -->|Fichier| RDT[RDT Client]
  RDT -->|Écriture finale| L[Bibliothèque / import Arr]
  H -->|Flux direct| LR[Lecteur]
  H -->|Flux si proxy nécessaire| EXT[Proxy externe configuré par AIOStreams]
  EXT --> LR
```

DDL Bridge est absent de ce second schéma. MediaFlow peut rester une brique
externe du client de lecture ; aucun appel à son API de génération d'URL,
aucun secret MediaFlow et aucune dépendance MediaFlow ne sont nécessaires
dans le Bridge cible. AIOStreams organise la lecture selon ses capacités
réelles. Prowlarr et RDT ne participent jamais au parcours Stream.

## 3. Frontières de responsabilité

| Composant | À sa charge | Hors périmètre |
|---|---|---|
| Plugin de catalogue | Requête/endpoint propre au site, parsing, navigation autorisée, identifiant stable, métadonnées du contenu, liens source, validation de l'édition | Client de débrideur ou de solver privé, secrets de débrideur, proxy, navigateur, cache vidéo, remise RDT |
| SDK | Contrats typés et compatibles, accès aux façades autorisées du noyau, signaux d'échec | Client réseau du débrideur, choix arbitraire de compte/origine, octets vidéo, secrets |
| Noyau | Fédération, identité, classement, validation, qualification et politiques de remise, sessions HTTP, solver et renderer, API officielles, cache de métadonnées, diagnostics et sécurité | Parsing propre à un site intégré dans le noyau, transport ou stockage des médias |
| Prowlarr / Arr | Indexation côté Arr, sélection de la release, création de la demande, suivi/import | Résolution de sources propre au plugin |
| RDT Client | Téléchargement et débridage final lorsque son contrat le prévoit, progression, fichier final | Transport Stream |
| AIOStreams / lecteur | Agrégation, sélection, gestion des en-têtes et du proxy, transport, cache vidéo, lecture, seeks, éventuel transcodage | Fonctionnalités propres à la recherche des plugins de Bridge |

Règle de conception : une fonctionnalité générique partagée par plusieurs
sources est d'abord recherchée dans le noyau. Compléter le service existant et
le SDK, ne pas introduire un deuxième client ou une voie parallèle. Une
particularité métier ou de parsing reste au plugin.

## 4. Services communs du moteur et contrat SDK

Conserver le SDK 1.2 déjà intégré, les anciens constructeurs de ProviderContext
et les compatibilités 1.0/1.1. Les changements additionnels doivent être
compatibles, documentés et testés. Ne pas promettre un symbole ou une capacité
que le registre ne livre pas effectivement.

Depuis la 0.9.0 (SDK 1.3), le noyau publie aussi les fonctions de nommage, et
fournit les titres (TMDB, Wikidata, Cinemeta, isolées les unes des autres) par
`query.media`. Les sources sont interrogées en parallèle sous une échéance
commune ; l'échec d'une source ne touche qu'elle, et les appels identiques sont
partagés.

### 4.1 HTTP, sessions et solver

- Client HTTP filtré du noyau, isolation instance/compte/origine, génération de
  configuration, expiration, domaine/chemin des cookies, renouvellement
  mutualisé et borné. Aucun secret de compte ne quitte sa portée autorisée.
- Solver central : turnsolver, service externe, derrière `context.solver`
  (SDK 2.0 ; `context.renderer` y délègue). Utiliser HTTP direct pour les APIs
  et les pages sans besoin de JavaScript. Respecter `SOLVER_ENABLED`,
  `allow_render`, les droits par instance et les contrôles que le bridge
  garantit réellement : adresse demandée et adresse finale, pas le trafic du
  navigateur. Aucune authentification privée transférée par le rendu. Voir
  [TURNSOLVER.md](TURNSOLVER.md).
- Un HTTP 200 ne valide pas une page de vérification. Propager les erreurs
  typées, délais, limitation et interaction humaine ; poursuivre les autres
  sources autorisées sans mise en attente bloquante.

### 4.2 Débrideurs : une infrastructure commune, plusieurs politiques

Le registre et les services du noyau possèdent les comptes, secrets,
adaptateurs d'API officielles, autorisations, quotas, délais et diagnostics.
Le plugin ne possède pas de clé de débrideur. Une façade par instance vérifie
les droits effectifs et n'est pas activée par la seule déclaration de
manifeste. Les interfaces sont distinctes pour les constats de métadonnées
et la remise d'une référence utilisable, sans dupliquer l'adaptateur.

Préserver `context.debrid`, le parcours déclaratif et le chemin de
préqualification avant publication, décrits dans
[CONTRAT-PLUGINS-DEBRID.md](CONTRAT-PLUGINS-DEBRID.md).
L'inspection retourne des informations bornées, typées et expurgées ; un
constat, nom de fichier ou identifiant opaque ne constitue pas un droit de
livraison. Vérifier l'identité de l'édition et les autorisations à la remise.

Pour Download, RDT conserve le téléchargement et le traitement final prévu
par son contrat. Remettre une référence compatible, pas une URL CDN éphémère
incompatible avec la tâche. Ne pas supposer que deux comptes d'un même
débrideur sont équivalents. Éviter la double résolution et les replis implicites.

Pour Stream, un service commun peut obtenir une URL utilisable dans le cadre
des APIs officielles et des autorisations effectives, si nécessaire au contrat
du client. Ne pas créer un client AllDebrid réservé à Stream. Comptes et
politiques peuvent être distincts, mais adaptateurs, validation et quotas sont
centralisés. Préserver la résolution au moment utile, éviter les opérations
de déblocage en masse et les appels payants non nécessaires pendant search.
Une vérification ne se traite que par turnsolver, jamais par le noyau ni un plugin.

## 5. Deux usages : politique de source, de lien et de profil

La candidate SDK 1.2 possède déjà `stream` et `download` au manifeste.
Conserver ce contrat. Les plugins anciens sans déclaration explicite restent
admis aux deux parcours selon leurs capacités réelles et la qualification.
Une recherche Stream ne lance pas un plugin Download seul, et inversement.

La déclaration du fournisseur est une borne supérieure, pas une garantie
pour chaque candidat. Une même release peut contenir des liens directs,
HLS, fichiers d'archive, parties multiples ou références non lisibles.
Conserver au niveau approprié (candidat/résolution/politique de sortie) :
typologie, usages admissibles, identité, titre, saison/épisode, qualité, langue,
taille, hébergeur, en-têtes nécessaires et échéance. Ne pas inventer une
capacité, un nom de fichier ou un format si la source ne le confirme pas.

| Type de résultat qualifié | Download | Stream |
|---|---|---|
| Fichier HTTP direct | Selon capacité démontrée du destinataire RDT | Si vidéo reconnue, accessible et compatible |
| HLS | Seulement si prise en charge démontrée du parcours Download | Si manifeste et conditions utilisables en aval |
| Référence d'hébergeur | Si la politique RDT et le compte l'acceptent | Pas annoncée comme vidéo ; seulement après remise d'une source utilisable ou support explicite confirmé en aval |
| Page intermédiaire | Pas un lien final | Pas une vidéo |
| Archive / paquet multipartie | Si complet et admis | Non comme flux directement lisible |
| Action humaine, accès privé non transmissible | Écarté/suspendu avec motif | Écarté avec motif |
| Expiré, inconnu, invalide | Revalidation autorisée ou écart | Revalidation autorisée ou écart |

La règle de sélection s'applique avant publication et au moment de la remise.
Une décision est accompagnée d'un motif normalisé ; aucun rejet silencieux.

### Cache et identité

Le cache local concerne les recherches, métadonnées, constats bornés et
résolutions. Aucun cache de segments. Les métadonnées neutres peuvent être
partagées entre profils/usages. En revanche les décisions ou résultats qui
dépendent de l'usage, du compte, du profil, de la génération du secret,
du fournisseur, de la langue ou de la politique sont isolés, y compris les
requêtes concurrentes et le cache négatif. Vérifier `provider_key`,
`inspection_key`, les caches de qualification et les couloirs single-flight.

Ne pas changer l'identité durable d'une édition, les GUID Newznab ou les
remises existantes à cause de cette séparation. Ne pas persister une URL
signée ou privée, ni une session, en clair dans un cache ou une réponse
diagnostique. Une panne, un 429 ou une interaction ne sont pas une absence
durable de résultats.

## 6. Sortie Stream : contrat de remise, pas transport

Voir [STREAM.md](STREAM.md) pour le comportement cible et les essais à mener.
Pour le profil privé de confiance AIOStreams, remettre uniquement une URL
réellement exploitable, les métadonnées utiles et les en-têtes de lecture
autorisés dont le destinataire sait se servir. Le standard Stremio prévoit
`stream.url`, `behaviorHints.proxyHeaders.request` et, lorsque ces en-têtes
sont fournis, `behaviorHints.notWebReady: true`.

Ne pas convertir arbitrairement un lien d'hébergeur en URL de vidéo. Si
AIOStreams n'accepte pas une référence ou ne préserve pas ses paramètres, le
diagnostiquer et limiter le chemin Stream aux résultats compatibles.
Une URL signée peut être remise au seul consommateur privé autorisé si son
usage hors du noyau est permis ; vérifier durée et origine, ne jamais la
journaliser. Liste d'en-têtes restrictive ; aucun secret de compte, cookie
de session, authentification privée ou jeton de vérification à exporter.

Les validations de la source, du fichier et de l'épisode, ainsi que les
conditions du destinataire, doivent être communes aux étapes de sélection
et de sérialisation. La sortie ne dépend pas de MediaFlow côté Bridge.

Un lien différé ou une redirection contrôlée reste possible seulement si
réellement compatible avec le client, revalidé avant remise et sans transport
des octets ; ne pas supposer qu'une redirection relaie les en-têtes.
Ne pas transmettre d'URL interne Docker comme adresse du média à un lecteur
externe. Une configuration de proxy en aval peut suffire si cette portée
réseau est démontrée.

## 7. Sortie Download : capacités RDT

Conserver [CAPACITES_RDT.md](CAPACITES_RDT.md) : découverte du débrideur
actif, des hébergeurs et de leurs capacités, mode natif quand disponible,
mode compatible avec les versions RDT existantes. Les PR upstream #1097
et #1100 ne sont jamais une dépendance obligatoire avant publication
effective de leurs fonctions. Traiter les débrideurs pris en charge ou
non, les réponses invalides, expirations et pannes, sans inventer d'état.

Réutiliser la session RDT et les clés déjà configurées côté RDT pour ses
propres opérations ; le Bridge ne récupère pas ces clés. Les anciens
réglages statiques ne sont qu'un secours contrôlé tant que la migration
n'est pas démontrée. Ne jamais supposer AllDebrid par défaut.

Garder le protocole Newznab/NZB et les catégories RDT ; une demande déjà
acceptée, annulée ou expirée n'est pas rejouée. Réconcilier un envoi
incertain avant tout nouvel envoi. Un échec par miroir ne commande pas
une nouvelle tâche si un autre miroir admissible existe.

## 8. Transition depuis 0.7.0

| Éléments de la candidate historique | Cible |
|---|---|
| SDK 1.2, registre, préqualification, politiques réseau, capacités RDT | Conserver et consolider |
| `StreamUnlocker`, client API et modèles nécessaires au traitement des liens | Réutiliser la logique de résolution autorisée dans les services communs ; pas de client dédié à Stream |
| `BlockCache`, `Meter` lié au transport, modules de service vidéo | Retirer du chemin opérationnel, puis nettoyer les dépendances devenues inutiles |
| `/play/`, `serve_cached`, `Range`, cache de fichiers | Aucun relais ; garder seulement une éventuelle redirection contrôlée démontrée nécessaire |
| `integrations/mediaflow.py`, génération directe de liens MediaFlow | Retirer du Bridge cible, AIOStreams pilote son proxy |
| `compose.stream.yaml`, `STREAM_CACHE_*`, `MEDIAFLOW_*`, vues de cache/lecteur | Inventorier et retirer/déprécier ; une ancienne configuration ne réactive jamais le transport |
| Diagnostics, tests 4K, outils Mac | Remplacer les critères de transport par des tests de remise et d'interopérabilité ; conserver l'historique |

La décision D72 est annulée. Les décisions exclusivement liées au cache
vidéo sont historiques. Les données, volumes, anciennes images et commits
restent préservés jusqu'à validation d'un plan de migration. Ne pas lancer un
nettoyage destructif sur le lab. Une ancienne option de transport doit être
ignorée avec diagnostic ou explicitement refusée avant démarrage ; choisir
et documenter la stratégie compatible. Ne pas laisser un chemin activable.

## 9. Critères d'acceptation

- Registre réel : SDK 1.0, 1.1, 1.2 ; plugins Stream, Download, mixtes et anciens.
- Services communs : rendu autorisé, qualification contrôlée, refus et quotas,
  isolation des instances et des comptes, rotation des secrets, annulation.
- Recherche : bon média, bonne saison/épisode, résultats partiels, miroirs,
  cache neutre partageable et décisions spécifiques cloisonnées.
- Stream : HTTP, HLS, en-têtes autorisés, refus des secrets, expiration,
  aucun appel MediaFlow par Bridge et aucun relais vidéo, même si d'anciens
  réglages de cache sont présents.
- Download : RDT simulé en mode natif/compatible, cas non pris en charge,
  une seule remise corrélée et aucune tâche issue du Stream.
- Vérification réelle AIOStreams : manifeste privé, conservation des champs,
  proxy éventuel, lecture depuis client autorisé ; distinguer ce qui est
  testé de ce qui reste à confirmer.
- Tests unitaires, intégration, sécurité, CI, revue des AUD-01 à AUD-11,
  relecture finale et correction jusqu'à validation. Fixtures synthétiques,
  aucune remise ou téléchargement réel pendant la recette automatisée.

Le détail du chantier à transmettre à Claude est dans
[PROMPT-CLAUDE-RECENTRAGE.md](PROMPT-CLAUDE-RECENTRAGE.md). La version
du SDK, les signatures exactes et les fichiers de configuration livrés
doivent correspondre au code final, jamais à une proposition seule.
