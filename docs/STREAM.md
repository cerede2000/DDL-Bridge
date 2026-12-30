# Stream : remise de sources à AIOStreams

Depuis la 0.8.0, DDL Bridge ne sert **aucun média** : ni relais, ni cache vidéo,
ni proxy, ni MediaFlow ([ARCHITECTURE.md](ARCHITECTURE.md), prioritaire). Il
répond à AIOStreams avec des adresses et des métadonnées ; le lecteur, ou le
proxy choisi dans AIOStreams, lit la source. Le Stream ne crée aucune tâche RDT.

## 1. Ce qui est remis

Pour chaque fichier retenu : `url`, nom, titre, épisode, qualité, langue, taille
quand elle est connue, `behaviorHints.filename` et, si la source l'exige,
`behaviorHints.proxyHeaders.request` avec `notWebReady: true`.

| Source | Adresse remise |
|---|---|
| HTTP ou HLS directe, sans en-tête | l'adresse de la source |
| Directe avec en-têtes sans secret | l'adresse de la source et les en-têtes |
| Directe temporaire (`expires_at`), sans en-tête | `/play/…` sur le bridge : une **redirection 302** vers une adresse rafraîchie |
| Lien d'hébergeur, débrideur du Stream activé | `/play/…` : le déblocage officiel a lieu à l'ouverture, puis redirection 302 |

Une redirection ne contient aucun octet de la vidéo. Un `HEAD` ne débloque rien.

### En-têtes admis

`User-Agent`, `Referer`, `Origin`, `Accept`, `Accept-Language`, en caractères
imprimables, 512 au plus. `Referer` sans paramètres, fragment ni identifiants ;
`Origin` sans chemin. **Tout autre en-tête** (cookie, `Authorization`, clé,
jeton, `cf-clearance`…) rend la source indisponible : il n'est ni donné ni
retiré en silence.

### Motifs d'exclusion

Affichés dans la console (page Stream, et diagnostic d'un fournisseur) :
`entetes_non_transmissibles`, `archive`, `archive_multipartie`,
`autre_episode`, `hebergeur_sans_debrideur`, `reference_d_un_autre_compte`,
`adresse_injoignable_par_le_lecteur` (nom de service Docker).

## 2. AIOStreams

Ajouter le manifeste privé comme *Custom addon* (`ddl-bridge keys` l'affiche).
`PUBLIC_URL` et les adresses des sources doivent être joignables par AIOStreams
**et** par le lecteur.

**Proxy d'AIOStreams : ne pas l'appliquer à DDL Bridge.** Dans *Proxy →
Proxy Controls* (mode *Pro*), *Proxied Addons* liste les addons relayés : y
mettre les autres, pas DDL Bridge. Une liste vide relaie **tous** les addons ;
s'il n'y en a pas d'autre à relayer, désactiver le proxy.

Vérifié avec AIOStreams **v2.39.3** (l'image du banc, `lab/setup.py headers`),
sur un média synthétique :

| Cas | Résultat |
|---|---|
| Sans proxy | `proxyHeaders` et `notWebReady` conservés ; lecture 206 avec l'en-tête |
| Proxy intégré, fichier MP4 | AIOStreams envoie l'en-tête lui-même ; lecture 206 |
| Proxy intégré, HLS à segments relatifs | **cassé** : le segment relatif renvoie la liste de lecture |
| Source à en-tête secret | absente, avec et sans proxy |

Non vérifié : le proxy MediaFlow d'AIOStreams (son code n'emploie que
`/proxy/stream`, donc HLS non garanti), un lecteur réel (tous n'honorent pas
`proxyHeaders`), et AIOStreams chez vous si sa version diffère.

## 3. Débrideur du Stream

`STREAM_ALLDEBRID_ENABLED=true` et `STREAM_ALLDEBRID_API_KEY_FILE`
(`compose.stream.yaml`). Le client AllDebrid est le même que celui de la
préqualification ; avec la même clé, les deux partagent aussi limites et
pauses. Un lien virtuel obtenu avec une autre clé n'est jamais proposé.
La clé n'est jamais lue dans RDT Client.

## 4. Anciens réglages

`STREAM_CACHE_*`, `MEDIAFLOW_URL` et `MEDIAFLOW_API_PASSWORD` sont **ignorés**,
quelle que soit leur valeur, et nommés (sans valeur) au démarrage, par
`ddl-bridge check` et dans la console. Les retirer du Compose quand il vous
convient. L'ancien volume `stream-cache` n'est plus monté ni touché : le
supprimer ou non reste votre choix.

## 5. Vérifier

`contrib/mac/DDL-Bridge-Remise.command` : liste les flux d'un manifeste (Bridge
ou AIOStreams), vérifie le fichier choisi avec un seul octet et les en-têtes
annoncés, montre les hôtes traversés, ouvre VLC. Aucun jeton ni adresse affiché.

## 6. Historique

L'ancien cache disque 4K et le relais sont décrits dans
[la documentation 0.7.0](https://github.com/cerede2000/DDL-Bridge/blob/3179c23565f7bfbe484a7c97fda8062d4f40d813/docs/STREAM.md).
Ils sont retirés ; la 0.7.0 reste un point de retour.
