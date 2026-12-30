# Stream : AllDebrid à la lecture et cache disque

Le Stream (Stremio, AIOStreams) est un parcours à part du Download. Une recherche
ou une lecture ne crée **jamais** de tâche dans RDT Client, n'appelle ni Sonarr ni
Radarr, et n'écrit rien dans les dossiers de téléchargement ou de la
bibliothèque. Il fonctionne avec RDT désactivé, injoignable, ou réglé sur un
autre débrideur.

Les deux parties ci-dessous sont facultatives et désactivées par défaut.

## Mise en service

```bash
mkdir -p secrets && (umask 077; cat > secrets/stream_alldebrid_api_key)   # coller la clé, puis Ctrl-D
sudo chown 10001:10001 secrets/stream_alldebrid_api_key
docker compose -f compose.yaml -f compose.stream.yaml up -d
```

La clé est créée sur le site d'AllDebrid pour le bridge. Elle n'est jamais lue
dans RDT Client, n'est envoyée qu'à l'API AllDebrid, et n'apparaît ni dans les
journaux ni dans la console. Sans fichier de clé, le Stream AllDebrid reste
éteint avec le diagnostic `cle_absente` ; le reste fonctionne.

| Variable | Défaut | Rôle |
|---|---|---|
| `STREAM_ALLDEBRID_ENABLED` | `false` | proposer les liens d'hébergeur, débloqués à la lecture |
| `STREAM_ALLDEBRID_API_KEY_FILE` | — | fichier contenant la clé |
| `STREAM_CACHE_ENABLED` | `false` | lire les fichiers progressifs à travers le bridge |
| `STREAM_CACHE_DIR` | `/stream-cache` | volume **dédié** |
| `STREAM_CACHE_MAX_GIB` | `40` | taille totale |
| `STREAM_CACHE_SESSION_MAX_GIB` | `20` | taille par fichier lu |
| `STREAM_CACHE_BLOCK_MIB` | `8` | taille d'un bloc (1 à 64) |
| `STREAM_CACHE_READAHEAD_SECONDS` | `90` | lecture d'avance, estimée d'après le débit du lecteur |
| `STREAM_CACHE_MIN_FREE_GIB` | `10` | espace toujours laissé libre |
| `STREAM_CACHE_IDLE_TTL_SECONDS` | `1800` | un fichier non lu est effacé après ce délai |
| `STREAM_CACHE_MAX_MBPS` | `0` | débit maximal vers chaque lecteur servi par le cache ; 0 : sans limite |

Le cache ne démarre pas si le dossier n'est pas utilisable ou si l'espace libre
est sous la réserve ; la console dit pourquoi et la lecture se fait sans cache.
Rien n'est préalloué. Il n'efface que des répertoires qui ne contiennent que ses
propres fichiers. Quand un bloc ne peut pas être gardé (disque plein, erreur
d'écriture), la lecture d'avance du fichier est suspendue 30 s.

## Ce qui se passe

**Recherche.** Un résultat qui ne donne qu'un lien d'hébergeur pris en charge
apparaît marqué « AllDebrid », avec une adresse opaque du bridge. Aucun appel de
déblocage n'est fait, quel que soit le nombre de résultats : seule la liste des
hébergeurs (en cache) et l'état du compte sont consultés.

**Ouverture d'un flux.** Le bridge vérifie le jeton, le profil et le fichier
demandé, débloque **ce lien-là** (une seule fois même si le lecteur ouvre
plusieurs connexions), puis vérifie le nom, la taille, le type et le support des
plages. Une préparation différée est redemandée au plus toutes les 5 s ; passé
40 s, la réponse est 503 avec `Retry-After`, et la préparation continue.

Une autre édition, langue, saison ou qualité n'est jamais substituée. Un lien qui
exige une vérification humaine reste en attente : rien n'est automatisé.

**`HEAD`.** Sur un flux « AllDebrid », `HEAD` répond 200 avec `Accept-Ranges`,
sans taille, et ne débloque rien : le premier `GET` débloque. Sur une source
directe lue à travers le cache, `HEAD` fait une sonde d'un octet en amont.

## Chemins réseau

| Situation | Chemin des octets | Passe par le bridge |
|---|---|---|
| Source HTTP ou HLS directe, sans cache | lecteur → (302) → source | non |
| AllDebrid, sans cache | lecteur → (302) → serveur AllDebrid | non |
| Fichier progressif, cache actif | lecteur → bridge → source ou AllDebrid | oui |
| HLS, cache actif ou non | lecteur → source | non |
| Source exigeant des en-têtes | lecteur → MediaFlow → source (pas de second cache) | non |
| AIOStreams sans proxy | AIOStreams lit la liste ; le lecteur ouvre l'adresse du bridge | selon le cache |
| AIOStreams avec son proxy ou MediaFlow | lecteur → proxy → bridge → source | selon le cache |

Avec le cache actif, ne pas ajouter une seconde lecture d'avance devant le
bridge (tampon de MediaFlow ou proxy d'AIOStreams) : les deux se disputeraient le
débit. `PUBLIC_URL` doit être joignable par le lecteur.

Ces chemins avec AIOStreams, MediaFlow et VLC n'ont **pas** été essayés avec les
logiciels réels : ils découlent des réponses HTTP du bridge, testées sur des
doubles.

## Lecture et cache

- `HEAD`, `GET` entier, plages fermées, ouvertes et suffixes (206) ; hors du
  fichier ou plusieurs plages : 416.
- Le fichier est découpé en blocs ; les blocs demandés passent avant la lecture
  d'avance, qui est annulée après un saut. Deux lecteurs du même fichier
  partagent les mêmes téléchargements. Un bloc incomplet n'est jamais servi après
  un redémarrage.
- Une adresse temporaire qui expire est renouvelée. Si le fichier obtenu n'est
  plus le même (taille, validateur ou échantillon), le cache est jeté : les octets
  de deux fichiers ne sont jamais mélangés.
- Une source qui ignore les plages n'est pas téléchargée en entier : le lecteur
  est redirigé vers elle, sans cache.
- Au plus 16 lecteurs simultanés (503 ensuite). Le cache est évincé du moins
  récemment lu au plus récent, jamais pour un bloc en cours d'usage.
- Un jeton Stremio révoqué coupe la lecture en cours.

## Diagnostics

En-tête `X-DDL-Stream-Error` de `/play`, compteurs dans la console (`/admin`,
page Stream). Chaque demande autorisée reçoit un identifiant
(`X-DDL-Stream-Request`) repris dans les journaux et dans la liste des dernières
lectures de la console, avec une référence de session qui n'est pas le jeton.

| Code | HTTP | Sens |
|---|---|---|
| `cle_absente`, `cle_invalide`, `cle_bloquee` | 503 | clé du Stream |
| `compte_suspendu`, `compte_non_premium` | 503 | compte AllDebrid |
| `serveur_refuse` | 503 | AllDebrid refuse l'adresse du bridge (serveur ou VPN) |
| `stream_desactive` | 503 | lien d'hébergeur alors que le Stream AllDebrid est éteint |
| `interaction_requise` | 403 | la source demande une vérification humaine |
| `liste_hebergeurs_indisponible` | 503 | liste des hébergeurs jamais lue |
| `hebergeur_non_pris_en_charge`, `hebergeur_indisponible` | 503 | hébergeur |
| `quota_atteint`, `limite_hebergeur` | 503 | quota ou 429 |
| `preparation_en_cours` | 503 | `Retry-After` |
| `preparation_echouee` | 502 | AllDebrid abandonne |
| `fichier_introuvable` | 404 | lien mort |
| `lien_protege` | 403 | mot de passe exigé |
| `format_illisible` | 415 | archive ou non lisible |
| `reponse_html`, `lien_refuse`, `taille_incoherente`, `erreur_reseau`, `destination_refusee` | 502 | réponse inutilisable |
| `fichier_different`, `fichier_modifie` | 409 | ce n'est plus le fichier promis |
| `lien_expire` | 502 ou 503 | adresse périmée, non renouvelable |
| `plage_ignoree` | 502 | la source a cessé d'honorer les plages |

## Limites connues

- Une source sans `ETag` ni `Last-Modified`, dont le fichier serait remplacé à
  la même adresse par un fichier de même taille, n'est revérifiée (échantillon)
  que toutes les 10 minutes.
- Sans cache, le bridge redirige : si l'adresse expire pendant la lecture, c'est
  au lecteur de rouvrir l'adresse du bridge.
- Le débit n'est bridé que si `STREAM_CACHE_MAX_MBPS` le demande, et seulement
  pour ce qui passe par le cache.
- AllDebrid ne documente ni la durée de vie des liens débloqués ni un lien avec
  l'adresse IP qui les a demandés. Sans cache, le lecteur télécharge depuis une
  autre machine que le bridge : ce cas n'a pas été essayé sur le service réel.
- Aucune mesure 4K réelle n'a été faite : ni AllDebrid réel, ni VLC, ni
  AIOStreams. Voir `lab/stream_test.sh` (fichier synthétique) et
  `contrib/mac/DDL-Bridge-4K-Test.command` pour mesurer chez vous.

## Mesurer depuis le Mac

`contrib/mac/DDL-Bridge-4K-Test.command` lit l'adresse du manifest dans le
trousseau (service `DDL-Bridge-4K`, compte `manifest`) sans l'afficher, liste
les versions 4K d'un contenu, l'ouvre dans VLC, ou fait quatre lectures de 8 Mio
(début, 80 %, 25 %, 80 % de nouveau) avec statut, `Content-Range`, temps du
premier octet et débit. Avec un compte `admin` dans le même service, il relève
aussi la part venue du cache.
