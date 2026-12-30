# Raccorder les applications

> Voir [ARCHITECTURE.md](ARCHITECTURE.md) pour le périmètre approuvé.
> Les réglages historiques de transport média de la candidate 0.7.0 ne
> sont plus recommandés ; le code cible doit encore être intégré.

Ces réglages ont été appliqués et vérifiés sur le banc (voir [LAB.md](LAB.md))
avec Prowlarr 3.2.1, Sonarr 4.0.20, Radarr 7.1.2, rdt-client 2.0.147 et
AIOStreams 2.39.3.

## RDT Client

1. Version **2.0.147 ou plus** (les « Direct downloads » n'existent pas avant).
   La branche `integration` du fork `cerede2000/rdt-client` ne les contient pas.
2. Débrideur qui accepte l'ajout de liens : AllDebrid ou Real-Debrid dès la
   2.0.147, TorBox et Debrid-Link à partir de la 2.0.150. Le bridge le découvre
   seul ([CAPACITES_RDT.md](CAPACITES_RDT.md)).
3. Réglages → General → Categories : `sonarr,radarr`. **Sans cela, le test du
   client dans Sonarr et Radarr échoue** (« Category does not exist »).

Dans `.env` du bridge :

```ini
RDT_LINK_DELIVERY_ENABLED=true
RDT_BASE_URL=http://rdtclient:6500
RDT_USERNAME=…
RDT_PASSWORD=…            # ou RDT_PASSWORD_FILE
```

Pour le parcours indépendant Stream, voir [STREAM.md](STREAM.md). Les
adaptateurs de débrideurs sont communs ; leurs comptes et usages sont
isolés et aucune clé de débrideur n'est récupérée depuis RDT.

## Prowlarr

Indexers → Add → **Generic Newznab** :

| Champ | Valeur |
|---|---|
| URL | `http://ddl-bridge:8787` |
| API Path | `/api` |
| API Key | clé Newznab (`ddl-bridge keys`) |

Puis Settings → Apps → ajouter Sonarr et Radarr en « Full Sync ». N'ajoutez pas
le bridge à la main dans Sonarr ou Radarr.

## Sonarr et Radarr

Settings → Download Clients → **SABnzbd** :

| Champ | Valeur |
|---|---|
| Host / Port | `rdtclient` / `6500` |
| Username / Password | ceux de RDT (laisser API Key vide) |
| Category | `sonarr` ou `radarr` |

Un profil de qualité réglé sur la langue « Original » refuse les releases
`MULTi.VFF` d'un film anglophone (« English is wanted, but found French »).
Choisir « Any » ou « French » selon vos préférences.

Ensuite : Sonarr ou Radarr envoie le NZB de liaison à RDT, la tâche passe à
« Waiting for links », le bridge y ajoute les liens. Le suivi, le
téléchargement et l'import restent ceux de RDT.

## AIOStreams

Addons → **Custom** → Manifest URL : l'URL complète affichée par
`ddl-bridge keys`, qui se termine par `/manifest.json`. L'adresse doit être
joignable par AIOStreams ; les liens de lecture doivent être joignables dans
le périmètre autorisé du lecteur ou de son proxy externe. La cible remet
les URL et en-têtes de lecture autorisés sans appeler MediaFlow.
Vérifier la prise en charge effective des en-têtes et HLS avec la version
installée d'AIOStreams avant de publier une configuration validée.

## Stremio

Ajouter la même URL de manifeste. L'addon ne fournit que des flux
(`stream`) pour les identifiants IMDb.

## Proxy externe de lecture (facultatif)

AIOStreams ou le lecteur configure son proxy si nécessaire, y compris
MediaFlow. La cible DDL Bridge n'appelle pas MediaFlow et ne gère pas son
secret. Ne pas activer les réglages `MEDIAFLOW_*` historiques dans Bridge.
Le Bridge fournit des URL et des conditions de lecture autorisées ; si un
accès demande des secrets non transmissibles, il écarte explicitement la
source. Voir [STREAM.md](STREAM.md).

## FlareSolverr (facultatif, désactivé) — SDK 1.1

Sert uniquement à afficher une page HTML publique qui a besoin de JavaScript,
pour les fournisseurs qui ont `allow_render: true`, sur leurs propres domaines.
Jamais pour un CAPTCHA, un 403 ou un 429, et jamais avec une session. Une
instance FlareSolverr existante convient : le bridge lui impose son filtre
réseau à chaque rendu.

```ini
FLARESOLVERR_ENABLED=true
FLARESOLVERR_URL=http://flaresolverr:8191/v1
```

Domaines, réseau, essai, pannes et limites : [FLARESOLVERR.md](FLARESOLVERR.md).
Recette en une commande, sans RDT ni secret, depuis le conteneur actif :

```bash
docker exec ddl-bridge ddl-bridge render-check \
  --provider INSTANCE_DE_TEST \
  --url https://DOMAINE_DE_TEST_AUTORISE/js-test \
  --marker BRIDGE_JS_READY
```

## Notification (facultative)

`NOTIFY_WEBHOOK_URL` reçoit un message unique, sans lien, quand une tâche attend
une intervention manuelle.
