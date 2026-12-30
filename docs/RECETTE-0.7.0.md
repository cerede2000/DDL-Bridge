# Recette 0.7.0 (Cockpit, Docker Compose, Mac)

> **Architecture cible du 30/12/2026 :** voir [ARCHITECTURE.md](ARCHITECTURE.md). Le Bridge
> ne transporte plus aucun média dans la cible ; les fonctions de proxy,
> cache vidéo et intégration directe MediaFlow de la candidate 0.7.0 sont
> historiques, en attente de retrait du code. Ne pas les activer.
> **Procédure historique : ne pas exécuter les blocs d'activation du
> cache ni de suppression de volume.** La recette courante est
> [RECETTE-0.8.0.md](RECETTE-0.8.0.md).

Image publiée le 2026-12-30 : `ghcr.io/cerede2000/ddl-bridge-fr:sha-92cdd04`
(`sha256:4669251c51774d3378e1d1d23f5f9e7795fb05c08b01c816b3c5d60ae77bdaab`), sans
tag `test` ni `latest`. Rien n'est déployé par la session.

Faire les étapes dans l'ordre, et vérifier avant de passer à la suivante.

## 1. Mettre à jour, sans rien activer

```bash
cd /server/stacks/ddlbridge
bash update.sh ghcr.io/cerede2000/ddl-bridge-fr:sha-92cdd04   # scripts/stack
curl -fsS http://127.0.0.1:8787/version                       # 0.7.0
docker compose exec ddl-bridge ddl-bridge check
```

`update.sh` sauvegarde, ne change que la ligne `image:` de `ddl-bridge` et
revient seul en arrière si le service n'est pas sain. Garder les réglages
`RDT_DEBRID_PROVIDER` et `RDT_SUPPORTED_HOSTERS` pour l'instant.

Dans la console `/admin`, page RDT : vérifier le débrideur découvert, le mode
(`compatible` avec RDT Client 2.0.150) et la liste des hébergeurs. Faire une
recherche dans Sonarr ou Radarr et comparer aux habitudes. Ensuite seulement,
retirer les deux anciennes variables ([CAPACITES_RDT.md](CAPACITES_RDT.md)).

## 2. Activer le Stream AllDebrid

```bash
cd /server/stacks/ddlbridge
mkdir -p secrets
(umask 077; cat > secrets/stream_alldebrid_api_key)   # coller la clé, Entrée, Ctrl-D
sudo chown 10001:10001 secrets/stream_alldebrid_api_key
```

Ajouter à `ddl-bridge` dans `compose.yml`, **sans retirer** ce qui existe :

```yaml
    environment:
      STREAM_ALLDEBRID_ENABLED: "true"
      STREAM_ALLDEBRID_API_KEY_FILE: /run/secrets/stream_alldebrid_api_key
    volumes:
      - ./secrets/stream_alldebrid_api_key:/run/secrets/stream_alldebrid_api_key:ro
```

```bash
docker compose config -q && docker compose up -d ddl-bridge
```

Console, page Stream : « prêt ». Ouvrir un flux « AllDebrid » depuis AIOStreams
ou Stremio, puis vérifier dans RDT Client qu'aucune tâche n'est apparue.

## 3. Activer le cache disque

Choisir un disque qui a la place (40 Gio par défaut, plus 10 Gio toujours
libres). Ajouter :

```yaml
    environment:
      STREAM_CACHE_ENABLED: "true"
      STREAM_CACHE_MAX_GIB: "40"
      STREAM_CACHE_SESSION_MAX_GIB: "20"
      STREAM_CACHE_MIN_FREE_GIB: "10"
    volumes:
      - stream-cache:/stream-cache

volumes:            # à la racine du fichier, à côté des volumes existants
  stream-cache:
```

Pour un dossier du serveur à la place du volume nommé, le créer et le donner à
l'utilisateur du conteneur (`sudo chown 10001:10001 <dossier>`).

## 4. Mesurer depuis le Mac

Copier `contrib/mac/DDL-Bridge-4K-Test.command`, `chmod +x`, l'ouvrir et saisir
l'identifiant d'un contenu que vous avez le droit de lire. Choisir une version,
puis `m`. Relever pour chaque lecture le statut, le temps du premier octet et le
débit ; la seconde lecture à 80 % doit venir du cache. L'outil ne remplace pas
`~/Downloads/DDL-Bridge-4K-Auto.command`.

Puis lire le même fichier dix minutes dans VLC (`o`) et depuis AIOStreams, avec
un saut à 80 %, un retour à 25 % et de nouveau à 80 %.

## 5. Préqualification des pages intermédiaires

Seulement avec un plugin migré vers le SDK 1.2
([CONTRAT-PLUGINS-DEBRID.md](CONTRAT-PLUGINS-DEBRID.md)) : sans lui, rien ne
change.

```bash
cd /server/stacks/ddlbridge
(umask 077; cat > secrets/inspection_alldebrid_api_key)   # coller la clé, Entrée, Ctrl-D
sudo chown 10001:10001 secrets/inspection_alldebrid_api_key
```

```yaml
    environment:
      DEBRID_INSPECTION_ENABLED: "true"
      DEBRID_INSPECTION_ALLDEBRID_API_KEY_FILE: /run/secrets/inspection_alldebrid_api_key
    volumes:
      - ./secrets/inspection_alldebrid_api_key:/run/secrets/inspection_alldebrid_api_key:ro
```

Dans `providers.yaml`, sur l'instance migrée : `allow_debrid_inspection: true` et
`debrid_inspection_hosts`. Puis, à blanc (aucune tâche, aucun déblocage) :

```bash
docker compose config -q && docker compose up -d ddl-bridge
docker compose exec ddl-bridge ddl-bridge inspect-check --provider ma_source --query "Titre" --season 1
```

Attendu : des états `ready` et des tailles. Ensuite une recherche, puis **un
seul** téléchargement, et vérifier une seule tâche dans RDT Client.

## Retour arrière

```bash
cd /server/stacks/ddlbridge
bash rollback.sh <sauvegarde indiquée par update.sh>
```

Les variables `STREAM_*` sont ignorées par les versions précédentes. Ne pas
supprimer les volumes du bridge ; `stream-cache` seul peut l'être.
