# Recette 0.8.0 (Cockpit, Docker Compose, Mac)

La 0.8.0 ne transporte plus aucun média ([ARCHITECTURE.md](ARCHITECTURE.md)).
Image publiée le 30/12/2026 (commit `3448c6c`) :
`ghcr.io/cerede2000/ddl-bridge-fr:sha-3448c6c`
(`sha256:7607bdd684268f66619cfd2b49cf5bf47f312334ef9f494d23a204db7e17802c`), sans tag `test` ni `latest`. Rien n'est déployé par la session.

## 1. Mettre à jour

```bash
cd /server/stacks/ddlbridge
bash update.sh ghcr.io/cerede2000/ddl-bridge-fr:sha-3448c6c   # scripts/stack
curl -fsS http://127.0.0.1:8787/version               # 0.8.0
docker compose exec ddl-bridge ddl-bridge check
```

`update.sh` sauvegarde, ne change que la ligne `image:` de `ddl-bridge` et
revient seul en arrière si le service n'est pas sain.

`check` nomme les réglages ignorés (`STREAM_CACHE_*`, `MEDIAFLOW_*`). Les
retirer de `compose.yml` quand tout est validé, avec la ligne
`- stream-cache:/stream-cache`. Le volume lui-même n'est pas touché.

## 2. AIOStreams

1. Addon *Custom* : le manifeste affiché par `ddl-bridge keys` (inchangé).
2. *Proxy → Proxy Controls* (mode *Pro*) : DDL Bridge ne doit pas figurer dans
   *Proxied Addons* ; si la liste est vide, tous les addons sont relayés, donc la
   remplir avec les autres ou désactiver le proxy ([STREAM.md](STREAM.md)).
3. `PUBLIC_URL` et les adresses des sources : joignables depuis AIOStreams et
   depuis le lecteur.

## 3. Vérifier la remise, sans RDT

Depuis le Mac, `contrib/mac/DDL-Bridge-Remise.command` (`chmod +x`), avec le
manifeste d'AIOStreams dans le trousseau, sur un contenu que vous avez le droit
de lire : choisir un flux, `v`, puis `o`.

Attendu : `HTTP 206`, le fichier servi par la source ou le débrideur, jamais par
le bridge ; aucune tâche dans RDT Client. Dans la console, page Stream : les
refus et leurs motifs (`entetes_non_transmissibles` pour une source qui exige
une session).

## 4. Vérifier le téléchargement

Une recherche dans Sonarr ou Radarr, **un seul** grab, une seule tâche dans RDT
Client.

Si la préqualification est activée et que la recherche ne rend plus de résultat,
regarder les motifs dans la console. `compte_debrideur_different` : la clé de
préqualification n'est pas celle du compte de RDT.
`compte_debrideur_non_verifie` : RDT n'annonce pas son compte ; après
vérification par vous, ajouter à `compose.yml`
`DEBRID_INSPECTION_SAME_ACCOUNT_AS_RDT: "true"`.

## Retour arrière

```bash
cd /server/stacks/ddlbridge
bash rollback.sh <sauvegarde indiquée par update.sh>
```

La 0.7.0 relit les anciens réglages : s'ils sont encore dans le Compose restauré,
son cache vidéo redevient actif.

## Ce qui n'a pas été vérifié

Un lecteur réel, AllDebrid réel, votre RDT Client, votre AIOStreams et vos
plugins. Voir [VALIDATION.md](VALIDATION.md).
