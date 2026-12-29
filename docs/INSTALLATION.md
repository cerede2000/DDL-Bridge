# Installation

Prérequis : Docker avec Compose 2.24 ou plus, Linux amd64.

## 1. Récupérer les fichiers

```bash
git clone https://github.com/cerede2000/DDL-Bridge
cd DDL-Bridge
cp .env.example .env
```

L'image est `ghcr.io/cerede2000/ddl-bridge-fr` (`:test` pour la version d'essai). Elle est
publique : aucune connexion à GitHub n'est nécessaire (`docker compose pull`).
`docker compose up -d --build` la construit sur place à la place.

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
ce qu'il faut pour Stremio : `/<jeton>/…` et `/play/…` — jamais `/admin` ni
`/diagnostics`.

## Volumes

| Chemin | Contenu | Accès |
|---|---|---|
| `/data` | base SQLite, clés générées | lecture et écriture, utilisateur 10001 |
| `/config` | `providers.yaml`, `profiles.yaml`, plugins | lecture seule (voir [ADMIN.md](ADMIN.md)) |

Le conteneur tourne sans root, sans capacité, avec un système de fichiers en
lecture seule. Il ne monte ni bibliothèque, ni socket Docker.

## Mettre à jour

Fixez une version (`DDL_BRIDGE_IMAGE=…:sha-xxxxxxx`), sauvegardez `/data`
(voir ci-dessous ou [EXPLOITATION.md](EXPLOITATION.md)), puis
`docker compose pull && docker compose up -d`.

### Mise à jour et retour arrière depuis Cockpit

Trois scripts, sans `.env` obligatoire : [`scripts/stack/`](../scripts/stack).
Dans le terminal de Cockpit, pour une pile `/server/stacks/ddlbridge/compose.yml`
et un service `ddl-bridge`. Aucun ne supprime de volume ; **ne jamais utiliser
`docker compose down -v`**.

```bash
# Une fois : récupérer les scripts au commit livré (remplacer COMMIT).
sudo -i
mkdir -p /server/stacks/ddlbridge/outils && cd /server/stacks/ddlbridge/outils
for f in common.sh compose_image.py backup.sh update.sh rollback.sh; do
  curl -fsSLO https://raw.githubusercontent.com/cerede2000/DDL-Bridge/COMMIT/scripts/stack/$f
done

# Mettre à jour : sauvegarde, puis remplacement du seul service ddl-bridge.
bash update.sh ghcr.io/cerede2000/ddl-bridge-fr:sha-XXXXXXX /server/stacks/ddlbridge
```

Les scripts reprennent les fichiers Compose avec lesquels le conteneur a été
créé (plusieurs `-f` compris) et ont besoin de `common.sh` et
`compose_image.py` à côté d'eux. Pour une autre instance :
`SERVICE=nom bash update.sh …`.

Seule la valeur `image:` du service visé est réécrite : commentaires, variables,
secrets, montages et autres services restent à l'octet près. Avant tout arrêt,
`docker compose config` est comparé avant et après ; la mise à jour s'arrête si
autre chose changerait, ou si l'image est écrite par une ancre YAML, un alias ou
une fusion `<<:` (écrivez-la alors directement dans le service).

`update.sh` tire l'image (rien n'est modifié si elle est introuvable), prépare
et vérifie le fichier Compose, lance `backup.sh`, recrée ce seul service, attend
qu'il soit sain et affiche `/version`. S'il ne devient pas sain, ou si la mise à
jour est interrompue avant ce constat, `rollback.sh` rétablit l'image d'avant.
Fermer l'onglet du terminal n'interrompt rien. Un message `ATTENTION` signale
que la configuration du service a changé depuis sa création : ces changements
partent avec la mise à jour.

`backup.sh` seul écrit `/server/stacks/ddlbridge/sauvegarde-AAAAMMJJ-HHMMSS`
(lisible par root seulement, car elle contient les secrets) :

| Élément | Contenu |
|---|---|
| `image.txt` | image en service, digest, commit, étiquette locale `ddl-bridge-retour:…` |
| fichiers Compose, `.env` s'il existe | tels quels |
| `config/`, `profiles/` | `providers.yaml`, `profiles.yaml`, plugins |
| `data/` | base SQLite, secrets générés, jetons |
| `secrets-fichiers/` | secrets fournis par des variables `*_FILE` |

#### Retour arrière

```bash
cd /server/stacks/ddlbridge
ls -d sauvegarde-*           # prendre celle faite AVANT la mise à jour
bash outils/rollback.sh sauvegarde-AAAAMMJJ-HHMMSS
```

Le script remet l'image d'avant **par son digest** (le tag `:test` a pu bouger)
et le `profiles.yaml` sauvegardé : les anciennes versions refusent les champs
qu'elles ne connaissent pas, comme `max_results`. Il vérifie d'abord que
l'ancienne image sait lire ce fichier, arrête le service, sauvegarde l'état
actuel (le service reste arrêté jusqu'à la fin du retour) et laisse tels
quels `providers.yaml`, les plugins, les secrets, `.env` et la base.

Avec `PROFILES_DIR`, le profil est remis dans le dossier dédié si l'ancienne
image sait le lire ; sinon dans `/config`. Le fichier écarté est gardé sous le
nom `profiles.yaml.nouveau`.

| Option | À utiliser seulement si |
|---|---|
| `--with-config` | `providers.yaml` ou un plugin a été modifié depuis et l'ancienne version le refuse |
| `--with-database` | la base est abîmée, ou l'ancienne image ne démarre pas dessus. **Tout ce qui a été créé depuis la sauvegarde est perdu** (releases, NZB émis, remises) : RDT peut alors contenir des tâches que le bridge ne connaît plus |

La base n'a pas besoin d'être restaurée pour revenir à `270489f` ni à
`98e14d6` : elles lisent le schéma actuel (vérifié par `lab/rollback_test.sh`).

Sans sauvegarde d'avant la mise à jour, pour revenir à `270489f` : retirez de
`profiles.yaml` les champs apparus depuis (`min_size_gb`, `video_codecs`,
`excluded_video_codecs`, `audio_codecs`, `excluded_audio_codecs`, `sources`,
`excluded_sources`, `hdr`, `excluded_hdr`, `unknown`, `exclude_packs`,
`exclude_cam`, `language_order`, `resolution_order`, `source_order`,
`video_codec_order`, `audio_codec_order`, `hdr_order`, `provider_priority`,
`sort`, `max_results`, `max_per_resolution`), puis remettez l'ancienne
ligne `image:`.

### Passer à la version de l'audit de 00f212e

La base est migrée au premier démarrage, sans perte : releases, remises, clés et
jetons sont gardés. Les liens `/play` déjà émis expirent (relancez la
recherche), et changer `STREMIO_TOKEN` révoque désormais l'ancienne valeur.
Retour arrière et impacts : [AUDIT-00f212e.md](AUDIT-00f212e.md).

### Passer d'une image antérieure à l'audit (`sha-ca8ce07`)

L'identité des releases a changé. Au premier démarrage, l'index local et ses
caches sont reconstruits, et les remises encore ouvertes sont abandonnées
(`mise_a_jour_relancer_le_grab`) : supprimez la tâche « Waiting for links »
dans RDT puis relancez le grab depuis Sonarr ou Radarr. Une release déjà prise
change d'identifiant et peut être proposée de nouveau. Les clés, jetons et
remises terminées sont conservés.
