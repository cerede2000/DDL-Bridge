# Recette 0.10.0 (laboratoire utilisateur)

turnsolver remplace FlareSolverr ; SDK 2.0. Aucune migration de base ; `/play`,
NZB et GUID inchangés depuis la 0.9.0. Les plugins actuels ne changent pas.

Image à essayer, publiée avec l'accord du mainteneur, sans `test` ni `latest` :
`ghcr.io/cerede2000/ddl-bridge-fr:sha-015b2d0`
(`sha256:e4563e41f4eb2ff84047a94cbf4e110c5a634f6a4ecad56bc2534bd3fd54dc15`).

Point de retour : `ghcr.io/cerede2000/ddl-bridge-fr:sha-8e66c25` (0.9.0).

## 1. Sauvegarder le Compose

```bash
cd /server/stacks/ddlbridge
cp -p compose.yml compose.yml.avant-0.10.0
```

## 2. Ajouter turnsolver au `compose.yml`

Nouveau service, sur un réseau commun avec `ddl-bridge`, **sans port publié** :
son API n'a pas d'authentification.

```yaml
  turnsolver:
    image: ghcr.io/cerede2000/turnsolver:latest
    restart: unless-stopped
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    mem_limit: 2g
    shm_size: 1g
    environment:
      TURNSOLVER_MAX_BROWSERS: "2"
    networks: [default]
```

Dans `ddl-bridge`, remplacer les lignes `FLARESOLVERR_*` par :

```yaml
      SOLVER_ENABLED: "true"
      SOLVER_URL: "http://turnsolver:8191"
      SOLVER_TIMEOUT_MS: "60000"
      SOLVER_MAX_CONCURRENCY: "2"
```

`ddl-bridge` doit avoir `default` dans ses `networks`. Le réseau vers
FlareSolverr peut être retiré du service ; FlareSolverr lui-même n'est pas
touché. Puis :

```bash
docker compose config -q && docker compose up -d turnsolver
```

## 3. Mettre à jour le bridge

```bash
bash update.sh ghcr.io/cerede2000/ddl-bridge-fr:sha-015b2d0   # scripts/stack
```

`update.sh` sauvegarde, ne change que la ligne `image:` de `ddl-bridge` et
revient seul en arrière si le service n'est pas sain.

## 4. Contrôles en lecture seule

```bash
curl -fsS http://127.0.0.1:8787/version      # 0.10.0, SDK 2.0
curl -fsS http://127.0.0.1:8787/readyz
docker compose exec ddl-bridge ddl-bridge check
docker compose exec ddl-bridge ddl-bridge renderer-test
docker compose logs --since 10m ddl-bridge turnsolver
```

`renderer-test` doit donner quatre lignes `ok` (dns, connexion, api, addons),
puis les domaines de chaque fournisseur `allow_render`.

## 5. Ce qu'il faut essayer

| Essai | Attendu |
|---|---|
| Vos plugins actuels | chargés sans changement, mêmes résultats sur les pages directes |
| Une page derrière un écran de vérification Cloudflare | passée par turnsolver ; sinon `verification_required` |
| Une page qui n'a besoin que de JavaScript | `rendu_indisponible` (limite connue, voir ci-dessous) |
| `docker compose stop turnsolver`, puis une recherche | les autres sources répondent ; aucune « liste vide » pour la source rendue |

## Retour arrière

```bash
cd /server/stacks/ddlbridge
bash rollback.sh <sauvegarde indiquée par update.sh>
cp -p compose.yml.avant-0.10.0 compose.yml && docker compose up -d --no-deps ddl-bridge
```

La 0.9.0 ignore les `SOLVER_*`. Un plugin passé au SDK 2.0 ne se charge pas sur
elle : garder sa version précédente.

## Limites connues

- turnsolver 0.2 n'exécute le JavaScript d'une page que derrière un écran de
  vérification. Les sources qui dépendent d'un rendu simple ne fonctionnent pas
  tant que turnsolver n'a pas d'option de rendu forcé.
- Aucun filtre réseau sur le navigateur de turnsolver.
- Détail : [TURNSOLVER.md](TURNSOLVER.md).

## Ce qui n'a pas été vérifié

Un vrai site protégé, `/resolve` et `/loadix/*` sur les services réels, et vos
plugins.
