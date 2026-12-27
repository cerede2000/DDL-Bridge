# Raccorder les applications

Ces réglages ont été appliqués et vérifiés sur le banc (voir [LAB.md](LAB.md))
avec Prowlarr 3.2.1, Sonarr 4.0.20, Radarr 7.1.2, rdt-client 2.0.147 et
AIOStreams 2.39.3.

## RDT Client

1. Version **2.0.147 ou plus** (les « Direct downloads » n'existent pas avant).
   La branche `integration` du fork `cerede2000/rdt-client` ne les contient pas.
2. Débrideur **AllDebrid** ou **Real-Debrid** : ce sont les seuls qui acceptent
   l'ajout de liens.
3. Réglages → General → Categories : `sonarr,radarr`. **Sans cela, le test du
   client dans Sonarr et Radarr échoue** (« Category does not exist »).

Dans `.env` du bridge :

```ini
RDT_LINK_DELIVERY_ENABLED=true
RDT_BASE_URL=http://rdtclient:6500
RDT_USERNAME=…
RDT_PASSWORD=…            # ou RDT_PASSWORD_FILE
RDT_DEBRID_PROVIDER=alldebrid
```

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
joignable par AIOStreams, et `PUBLIC_URL` / les liens de lecture par le lecteur.

## Stremio

Ajouter la même URL de manifeste. L'addon ne fournit que des flux
(`stream`) pour les identifiants IMDb.

## MediaFlow (facultatif)

Nécessaire seulement pour un flux qui exige des en-têtes secrets (serveur de
fichiers protégé). Sans MediaFlow, ces flux ne sont pas proposés.

```ini
MEDIAFLOW_URL=https://mediaflow.exemple.fr
MEDIAFLOW_API_PASSWORD=…
```

## FlareSolverr (facultatif, désactivé)

Sert uniquement à afficher une page qui a besoin de JavaScript. Il n'est jamais
appelé pour un CAPTCHA, un 403 ou un 429. Il faut l'activer globalement, lister
les domaines, et mettre `allow_render: true` sur le fournisseur.

Mode recommandé, avec filtrage réseau :

```ini
FLARESOLVERR_ENABLED=true
FLARESOLVERR_ALLOWED_HOSTS=exemple.org
```

```bash
docker compose --profile browser up -d
```

FlareSolverr est alors sur un réseau sans accès extérieur ; sa seule issue est
le proxy `egress`, qui n'autorise que ces domaines, sur les ports 80 et 443, et
refuse les services de CAPTCHA. Les sous-ressources d'autres domaines sont donc
bloquées : ajoutez-les à la liste si une page en a besoin.

Avec une instance FlareSolverr existante (`FLARESOLVERR_URL`), **ce filtrage ne
s'applique pas** au navigateur.

## Notification (facultative)

`NOTIFY_WEBHOOK_URL` reçoit un message unique, sans lien, quand une tâche attend
une intervention manuelle.
