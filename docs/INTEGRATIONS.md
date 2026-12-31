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
joignable par AIOStreams ; les liens de lecture doivent l'être par le lecteur.
Le bridge remet des adresses et, au besoin, des en-têtes sans secret.

**N'appliquez pas le proxy d'AIOStreams à DDL Bridge** (*Proxied Addons* sans
lui, ou proxy désactivé) : avec la v2.39.3, son proxy intégré comme MediaFlow
piloté par lui cassent le HLS à segments relatifs (et le HLS à en-têtes).
Détail et cas vérifiés avec les vrais composants : [STREAM.md](STREAM.md).

## Stremio

Ajouter la même URL de manifeste. L'addon ne fournit que des flux
(`stream`) pour les identifiants IMDb.

## turnsolver (facultatif, désactivé) — SDK 2.0

Rendu de pages, liens protégés, jetons de challenge et addons, pour les
fournisseurs qui ont `allow_render: true`. Le bridge ne traite aucun défi
lui-même.

```ini
SOLVER_ENABLED=true
SOLVER_URL=http://turnsolver:8191
```

```bash
docker compose --profile solver up -d
```

Réglages, droits, essai, pannes et limites (JavaScript exécuté seulement
derrière une vérification, aucun filtre réseau) : [TURNSOLVER.md](TURNSOLVER.md).

## Notification (facultative)

`NOTIFY_WEBHOOK_URL` reçoit un message unique, sans lien, quand une tâche attend
une intervention manuelle.
