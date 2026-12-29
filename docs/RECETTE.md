# Recette historique 0.4.0 depuis Cockpit

Pour la version actuelle, voir [Recette 0.5.0](RECETTE-0.5.0.md).
Cette procédure est conservée pour l’image 0.4.0 et le retour arrière.

Pile `/server/stacks/ddlbridge/compose.yml`, service `ddl-bridge`, sans `.env`.
Un bloc à la fois ; **s'arrêter à la première erreur**. Rien ici ne supprime de
volume, ne télécharge de média, ni ne modifie un autre service. Ne jamais lancer
`docker compose down -v` ni `--remove-orphans`.

Livraison : commit `f00a590`, image `sha-f00a590`, digest
`sha256:3c05d9f0c0abef9933b2b89fdbf5816017dab6cf8deb9296f9533d116248933c`.

## 1. Sauvegarder le Compose et récupérer les scripts

```bash
sudo -i
cd /server/stacks/ddlbridge
cp -p compose.yml compose.yml.avant-0.4.0
mkdir -p outils && cd outils
for f in common.sh compose_image.py backup.sh update.sh rollback.sh; do
  curl -fsSLO "https://raw.githubusercontent.com/cerede2000/DDL-Bridge/f00a59037045b1819d61573719cc64c950c2c90b/scripts/stack/$f" || break
done
ls
```

Les cinq fichiers doivent être listés.

## 2. Vérifier l'image

```bash
docker pull ghcr.io/cerede2000/ddl-bridge-fr:sha-f00a590
docker image inspect ghcr.io/cerede2000/ddl-bridge-fr:sha-f00a590 \
  --format '{{index .Config.Labels "org.opencontainers.image.revision"}} {{index .RepoDigests 0}}'
```

La révision doit commencer par `f00a590` et le digest être celui ci-dessus.

## 3. Trouver FlareSolverr

```bash
docker ps --format '{{.Names}}\t{{.Image}}' | grep -i flaresolverr
```

Avec le nom affiché :

```bash
docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' NOM
```

- Un réseau autre que `bridge` s'affiche : c'est lui.
- Seulement `bridge` : en créer un et y brancher FlareSolverr, sans le recréer
  (`docker network create ddl-rendu && docker network connect ddl-rendu NOM`).
  Le branchement disparaît si FlareSolverr est recréé : l'ajouter ensuite à son
  Compose.

## 4. Compléter `compose.yml`

Dans `ddl-bridge`, ajouter ces variables (le modèle complet est
`docs/examples/compose.ddlbridge.yaml`) :

```yaml
      DDL_SEARCH_LANGUAGE: "fr-FR"
      FLARESOLVERR_ENABLED: "true"
      FLARESOLVERR_URL: "http://NOM:8191/v1"
      FLARESOLVERR_TIMEOUT_MS: "20000"
      FLARESOLVERR_MAX_CONCURRENCY: "1"
```

Ajouter `rendu` à la liste `networks` du service en gardant les autres (si le
service n'en a pas, écrire `networks: [default, rendu]`), puis au premier niveau :

```yaml
networks:
  rendu:
    external: true
    name: RESEAU_TROUVE
```

FlareSolverr doit pouvoir joindre le bridge sur ce réseau : c'est là que passe
le filtre du navigateur (un port neuf par rendu, **rien à publier**). Rien à
configurer.

S'il existe déjà un bloc `networks:` au premier niveau, y ajouter seulement
`rendu`. Sur les fournisseurs qui ont besoin de JavaScript, dans
`providers.yaml` : `allow_render: true`. Puis vérifier, sans rien démarrer :

```bash
cd /server/stacks/ddlbridge && docker compose config -q && echo valide
```

## 5. Mettre à jour le seul bridge

```bash
cd /server/stacks/ddlbridge
bash outils/update.sh ghcr.io/cerede2000/ddl-bridge-fr:sha-f00a590 /server/stacks/ddlbridge
```

Le message `ATTENTION … configuration a changé` est attendu (étape 4). Le script
sauvegarde, recrée `ddl-bridge`, attend qu'il soit sain et affiche `/version`
(`0.4.0`). S'il échoue, il remet l'image d'avant.

```bash
docker compose ps
docker compose logs --since 5m ddl-bridge | grep -E "ERROR|Traceback" || echo "aucune erreur"
docker compose exec ddl-bridge ddl-bridge check
```

## 6. Essayer le rendu

```bash
docker compose exec ddl-bridge ddl-bridge renderer-test
```

Six lignes `ok` (dns, connexion, api, filtre, rendu, javascript), puis la liste
`rendu autorisé` avec les domaines de chaque fournisseur. Elle doit nommer les
vôtres et aucun autre. Si seule `filtre` échoue, FlareSolverr ne joint pas le
bridge : voir [FLARESOLVERR.md](FLARESOLVERR.md#le-filtre-réseau-imposé-au-navigateur).

Facultatif, avec une page d'un de ces fournisseurs (même chemin que le SDK) :

```bash
docker compose exec ddl-bridge ddl-bridge renderer-test \
  --provider ID --url https://domaine-du-fournisseur/page
```

## 7. Langues

Dans la console `/admin/` :

1. tableau de bord : langue `fr-FR`, origine des métadonnées, FlareSolverr
   actif ;
2. recherche de diagnostic d'un film connu (identifiant IMDb) : colonnes
   « Langue » et « Titres demandés ». Sans clé TMDB, les titres restent ceux de
   Cinemeta, en anglais ;
3. ajouter `search_language: en-US` à un fournisseur dans `providers.yaml`,
   attendre quelques secondes, refaire la recherche : sa langue et ses titres
   changent, les autres non. Refaire avec `fr-CA`, puis retirer la ligne.

Le diagnostic ne télécharge rien et ne crée aucune tâche RDT.

## 8. Vérifier que rien n'a bougé

- Prowlarr : « Tester » l'indexeur, puis une recherche manuelle depuis Radarr et
  Sonarr, **sans** lancer de téléchargement.
- Une release déjà vue avant la mise à jour n'est pas proposée comme nouvelle.
- Stremio et AIOStreams : le manifeste installé répond toujours.
- RDT Client : les tâches en cours sont intactes, aucune nouvelle.

## 9. Retirer le navigateur manuel (après validation)

À faire au plus tard avant toute mise à jour vers la 0.5.0, qui ne contient
plus ce navigateur ni son proxy.

Tant que ses blocs sont encore dans `compose.yml` :

```bash
cd /server/stacks/ddlbridge
docker compose stop manual-browser manual-egress
docker compose rm -f manual-browser manual-egress
```

Puis retirer de `compose.yml` les services `manual-browser` et `manual-egress`,
les réseaux `manual-control`, `manual-egress`, `manual-outbound` (et
`manual-control` de la liste de `ddl-bridge`), les variables
`MANUAL_BROWSER_URL`, `MANUAL_BROWSER_KEY`, `MANUAL_EGRESS_KEY`, et appliquer :

```bash
docker compose config -q && docker compose up -d --no-deps ddl-bridge
```

## 10. Plus tard : essai isolé de la 0.6.0 avec votre FlareSolverr

Aucun service existant n'est modifié : un projet Compose jetable démarre un
bridge, cinq faux sites et un faux RDT, et seul ce bridge parle à votre
FlareSolverr, à travers son propre filtre. Depuis une copie du dépôt :

```bash
RECETTE_FLARESOLVERR_NETWORK=NOM_DU_RESEAU \
RECETTE_FLARESOLVERR_CONTAINER=ddlflaresolverr \
DDL_BRIDGE_IMAGE=ghcr.io/cerede2000/ddl-bridge-fr:sha-XXXXXXX \
lab/recette_test.sh
```

Le résultat attendu finit par `recette : OK`. Avec `RECETTE_TURNSTILE=reel` en
plus, le vrai script de Cloudflare est chargé avec la clé d'essai (le réseau
doit joindre Internet). Cette variante n'a pas été essayée à travers le filtre.

## Retour arrière

```bash
cd /server/stacks/ddlbridge
ls -d sauvegarde-*                       # celle faite par l'étape 5
cp -p compose.yml compose.yml.0.4.0
cp -p compose.yml.avant-0.4.0 compose.yml
bash outils/rollback.sh sauvegarde-AAAAMMJJ-HHMMSS
```

La base, les secrets, les plugins et les remises créées depuis sont conservés.
Avant de toucher à quoi que ce soit, le script relit chaque fournisseur avec
l'ancienne image. Elle refuse `search_language`, `groups`, `search_titles` et un
plugin SDK 1.1 : s'il le signale, retirer ces lignes de `providers.yaml` (ou remettre
l'ancien plugin) puis le relancer. Si l'étape 9 a été faite, relancer ensuite
`docker compose up -d manual-egress manual-browser`.
