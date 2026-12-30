# Recette 0.8.1 (laboratoire utilisateur)

Version corrective de la 0.8.0. SDK 1.2, aucune migration de base. Image publiée
le 30/12/2026 avec l'accord du mainteneur (commit `565bd31`), sans tag `test` ni
`latest` :
`ghcr.io/cerede2000/ddl-bridge-fr:sha-565bd31`
(`sha256:d47ed4985dd0be07ec9958da560fdbb82f2f6f11a0ac37815fce56d41a5fb2e6`).
Rien n'est déployé par la session.

Image publiée précédente (point de retour), 0.8.0 :
`ghcr.io/cerede2000/ddl-bridge-fr:sha-3448c6c`
(`sha256:7607bdd684268f66619cfd2b49cf5bf47f312334ef9f494d23a204db7e17802c`).

## 1. Mettre à jour

```bash
cd /server/stacks/ddlbridge
bash update.sh ghcr.io/cerede2000/ddl-bridge-fr:sha-565bd31   # scripts/stack
```

`update.sh` sauvegarde, ne change que la ligne `image:` de `ddl-bridge` et
revient seul en arrière si le service n'est pas sain.

## 2. Contrôles en lecture seule

Aucune de ces commandes ne crée de tâche, ne télécharge ni ne modifie de réglage.

```bash
cd /server/stacks/ddlbridge
curl -fsS http://127.0.0.1:8787/version      # 0.8.1
curl -fsS http://127.0.0.1:8787/readyz
docker compose exec ddl-bridge ddl-bridge check
docker compose images ddl-bridge
docker compose logs --since 10m ddl-bridge
```

Deux essais interrogent en plus une source ou AllDebrid (quota consommé, ni RDT
ni téléchargement) :

```bash
docker compose exec ddl-bridge ddl-bridge inspect-check --provider MA_SOURCE --query "Titre"
docker compose exec ddl-bridge ddl-bridge render-check \
  --provider MA_SOURCE --url https://site.example/page --marker TEXTE
```

Dans la console :

| Page | Attendu |
|---|---|
| RDT Client, préqualification | « Compte de préqualification / RDT » : identique (constaté) ou identique (déclaré) |
| RDT Client, si « différent » | la clé de préqualification n'est pas celle du compte de RDT : aucune remise virtuelle, à corriger dans le Compose |
| RDT Client, si « inconnu » ou « constat périmé » | RDT n'annonce pas son compte ou ne répond plus ; la déclaration `DEBRID_INSPECTION_SAME_ACCOUNT_AS_RDT: "true"` ne vaut qu'après votre propre vérification |
| Stream | motifs des refus, sans titre ni adresse |

## 3. AIOStreams et lecteur

1. Addon *Custom* : le manifeste affiché par `ddl-bridge keys` (inchangé).
2. DDL Bridge **hors** du proxy d'AIOStreams, intégré ou MediaFlow
   ([STREAM.md](STREAM.md)) : avec la 2.39.3, le HLS à segments relatifs casse.
3. Sur un contenu que vous avez le droit de lire : lancer, avancer, revenir.
   Noter pour chaque source la nature (fichier direct, HLS, hébergeur) et le
   lecteur.
4. Si un lecteur ignore `proxyHeaders`, créer pour lui un profil avec
   `playback_headers: false` ([PROFILES.md](PROFILES.md)).

`contrib/mac/DDL-Bridge-Remise.command` montre depuis un Mac ce qu'un manifeste
remet (`v` : contrôle d'un octet).

## 4. Téléchargement

Une recherche dans Sonarr ou Radarr, **un seul** grab que vous avez choisi, une
seule tâche dans RDT Client. Ne rejouer aucun grab historique.

## Retour arrière

```bash
cd /server/stacks/ddlbridge
bash rollback.sh <sauvegarde indiquée par update.sh>
```

- La base reste celle en service : rien de ce qui a été remis depuis n'est perdu.
- Les liens de lecture `/play` émis par la 0.8.1 ne sont pas compris par la
  0.8.0 (404) : relancer la recherche dans le lecteur en redonne. Les liens émis
  par la 0.8.0 restent lisibles par la 0.8.1, sauf celui d'un fichier direct sans
  nom dont la source a renouvelé l'adresse : relancer aussi la recherche.
- Les NZB et leurs GUID ne changent pas.

## Ce qui n'a pas été vérifié

AllDebrid réel, votre RDT Client, votre AIOStreams, vos lecteurs et vos plugins.
En particulier la comparaison du compte sur un vrai RDT. Voir
[VALIDATION.md](VALIDATION.md).
