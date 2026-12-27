# Installation

Prérequis : Docker avec Compose 2.24 ou plus, Linux amd64.

## 1. Récupérer les fichiers

```bash
git clone https://github.com/cerede2000/DDL-Bridge
cd DDL-Bridge
cp .env.example .env
```

L'image est `ghcr.io/cerede2000/ddl-bridge-fr` (`:test` pour la version d'essai). Si le paquet GitHub est privé,
s'identifier d'abord avec un jeton `read:packages` :
`docker login ghcr.io -u <compte>`. Sans accès au paquet,
`docker compose up -d --build` construit l'image sur place.

## 2. Essayer (catalogue de démonstration)

```bash
docker compose -f compose.yaml -f compose.test.yaml up -d
docker compose -f compose.yaml -f compose.test.yaml exec ddl-bridge ddl-bridge keys
```

Pour lire la démo depuis un autre appareil, renseigner dans `.env` l'adresse de
la machine :

```ini
BRIDGE_BIND=0.0.0.0
PUBLIC_URL=http://192.168.1.10:8787
DEMO_MEDIA_URL=http://192.168.1.10:8788
```

Les liens « hébergeur » de la démo pointent vers un domaine fictif : RDT reçoit
bien la tâche et les liens, mais aucun débrideur ne pourra les télécharger.

## 3. Installer pour de vrai

```bash
docker compose up -d
docker compose exec ddl-bridge ddl-bridge check   # vérifie les fournisseurs
docker compose exec ddl-bridge ddl-bridge keys
```

Sans fournisseur activé dans `config/providers.yaml`, les recherches sont vides.
Voir [PROVIDERS.md](PROVIDERS.md).

## Réseau

Prowlarr, Sonarr et Radarr doivent joindre le bridge à l'adresse
`INTERNAL_URL`. Le plus simple est de brancher le bridge sur leur réseau Docker,
avec un fichier `compose.override.yaml` qui ne modifie pas leurs stacks :

```yaml
services:
  ddl-bridge:
    networks: [default, browser, arr]
networks:
  arr:
    external: true
    name: nom_de_votre_reseau
```

Sonarr et Radarr téléchargent eux-mêmes le NZB à cette adresse (Prowlarr les y
redirige) : `ddl-bridge:8787` doit donc être joignable par les trois.

Par défaut le port n'est publié que sur `127.0.0.1`. Derrière un reverse proxy,
`PUBLIC_URL` peut contenir un préfixe (`https://exemple.fr/ddl`). N'exposez que
ce qu'il faut pour Stremio : `/<jeton>/…` et `/play/…`.

## Volumes

| Chemin | Contenu | Accès |
|---|---|---|
| `/data` | base SQLite, clés générées | lecture et écriture, utilisateur 10001 |
| `/config` | `providers.yaml`, `profiles.yaml`, plugins | lecture seule |

Le conteneur tourne sans root, sans capacité, avec un système de fichiers en
lecture seule. Il ne monte ni bibliothèque, ni socket Docker.

## Mettre à jour

Fixez une version (`DDL_BRIDGE_IMAGE=…:0.1.0` ou `…:sha-xxxxxxx`), sauvegardez
`/data` (voir [EXPLOITATION.md](EXPLOITATION.md)), puis
`docker compose pull && docker compose up -d`. Rien ne se met à jour tout seul.
