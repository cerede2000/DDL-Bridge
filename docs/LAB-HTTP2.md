# HTTP/2 par instance — recette Cockpit

Base et image déclarée du lab : `7cea58c8057a3cdb1da0fb16bd938fd3342c6bec`.
La comparaison Git de `main` avec ce commit est identique (0 devant, 0 derrière).
Le correctif est livré en branche locale `lab/safehttp-http2`, sans push ni image
GHCR. Les plugins installés en volume ne font pas partie du dépôt : versions
et comportement réels restent à contrôler. Aucun plugin n'est remplacé.
Le seul paramètre à ajouter à l'instance Movix est `allow_http2: true`, hors
`config`. Conserver notamment `allow_render: false`, les origines, domaines
et la page d'information actuels. Aucune modification du réglage RDT.

## 1. Préparer les sources et réserver une fenêtre de maintenance

Transférer le bundle incrémental livré avec cette note dans
`/tmp/ddl-bridge-http2.bundle` (par votre canal de transfert de fichiers habituel).
Ce fichier n'est pas une image Docker. Depuis Cockpit, en root :

```bash
(
  set -euo pipefail
  git clone https://github.com/cerede2000/DDL-Bridge.git /server/ddl-bridge-http2-src
  cd /server/ddl-bridge-http2-src
  git checkout --detach 7cea58c8057a3cdb1da0fb16bd938fd3342c6bec
  git bundle verify /tmp/ddl-bridge-http2.bundle
  git fetch /tmp/ddl-bridge-http2.bundle refs/heads/lab/safehttp-http2
  git checkout --detach FETCH_HEAD
  git log -1 --oneline
  git diff --stat 7cea58c
  test -z "$(git status --porcelain)"
)
```

Comparer le commit affiché au SHA indiqué dans la livraison. Ces commandes
n'écrasent pas un checkout préexistant.

Avant l'installation, suspendre toute nouvelle recherche/grab automatique des
Arr et mettre la file RDT en pause le temps de l'intervention, par leurs
interfaces habituelles. Le bridge ne crée pas de tâche de lui-même, mais
une livraison déjà en attente dans sa base peut reprendre au démarrage.
Le simple acte de modifier le Compose n'est donc pas une garantie d'absence
de transfert si la chaîne existante continue à fonctionner.

## 2. Sauvegarder et construire, sans toucher au conteneur

```bash
(
  set -euo pipefail
  umask 077
  cd /server/stacks/ddlbridge
  test -f compose.yml
  test "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}}' ddl-bridge)" = ddl-bridge
  project=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' ddl-bridge)
  test -n "$project"
  docker compose -p "$project" -f compose.yml config -q
  old_id=$(docker inspect -f '{{.Image}}' ddl-bridge)
  old_revision=$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$old_id")
  test "$old_revision" = 7cea58c8057a3cdb1da0fb16bd938fd3342c6bec
  config_dir=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/config"}}{{.Source}}{{end}}{{end}}' ddl-bridge)
  test -n "$config_dir"
  test -d "$config_dir"
  test -f "$config_dir/providers.yaml"
  test ! -L "$config_dir/providers.yaml"

  backup=$(mktemp -d "$PWD/http2-backup-XXXXXXXX")
  chmod 700 "$backup"
  cp -a compose.yml "$backup/compose.yml"
  cp -a "$config_dir" "$backup/config"
  docker inspect ddl-bridge > "$backup/container.json"
  printf '%s\n' "$project" > "$backup/project"
  printf '%s\n' "$config_dir" > "$backup/config-path"
  printf '%s\n' "$old_id" > "$backup/old-image-id"
  old_tag="ddl-bridge-fr:rollback-$(basename "$backup")"
  docker image tag "$old_id" "$old_tag"
  printf '%s\n' "$old_tag" > "$backup/old-tag"
  docker image save -o "$backup/image.tar" "$old_tag"
  sha256sum "$backup/image.tar" > "$backup/image.tar.sha256"
  printf 'Sauvegarde : %s\n' "$backup"
  # L'état/DATA reste en place : ce patch ne change pas le schéma SQLite.

  cd /server/ddl-bridge-http2-src
  revision=$(git rev-parse HEAD)
  test -z "$(git status --porcelain)"
  git merge-base --is-ancestor 7cea58c8057a3cdb1da0fb16bd938fd3342c6bec "$revision"
  tag="ddl-bridge-fr:sha-${revision:0:7}"
  docker build --build-arg REVISION="$revision" -t "$tag" .
  test "$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$tag")" = "$revision"
  docker run --rm --network none --pull never --entrypoint /app/.venv/bin/python3 "$tag" -c 'import h2,httpx,httpcore,sys; print(sys.version); print("h2",h2.__version__,"httpx",httpx.__version__,"httpcore",httpcore.__version__); assert (h2.__version__,httpx.__version__,httpcore.__version__)==("4.4.1","0.28.1","1.0.9")'
  printf '%s\n' "$tag" > "$backup/new-tag"
  docker image inspect -f '{{.Id}}' "$tag" > "$backup/new-image-id"
  printf 'Image locale construite : %s\n' "$tag"
  printf 'Sauvegarde à utiliser : %s\n' "$backup"
)
```

La sauvegarde contient potentiellement des secrets : ne pas la partager.
Une image construite localement a un ID SHA-256, pas nécessairement un
RepoDigest GHCR. Ce script n'effectue aucun push et ne suppose aucun tag
distant corrigé. Si la révision réelle diffère, arrêter et analyser avant
de poursuivre. Ne pas lancer le banc Docker historique si le projet
`ddl-bridge-smoke` ou ses ports sont déjà utilisés.

## 3. Appliquer uniquement au bridge

Saisir le chemin de sauvegarde affiché à l'étape 2. Le fichier YAML de
configuration est modifié minimalement à l'aide du Python du conteneur
actuel, puis les champs communs sont validés par le nouveau conteneur
hors réseau. Le fichier Compose principal reste intact. Un petit override
fixe l'image locale (et interdit le pull), à réutiliser dans les commandes
Compose tant que le test dure. Dockman ne connaît pas cet override : ne pas
redéployer la stack depuis Dockman pendant la recette.

```bash
(
  set -euo pipefail
  umask 077
  cd /server/stacks/ddlbridge
  read -erp "Chemin de sauvegarde : " backup
  test -d "$backup/config"
  test -f "$backup/new-tag"
  project=$(cat "$backup/project")
  config_dir=$(cat "$backup/config-path")
  tag=$(cat "$backup/new-tag")
  test "$(docker inspect -f '{{.Image}}' ddl-bridge)" = "$(cat "$backup/old-image-id")"
  cmp -s compose.yml "$backup/compose.yml"
  cmp -s "$config_dir/providers.yaml" "$backup/config/providers.yaml"
  test "$(docker image inspect -f '{{.Id}}' "$tag")" = "$(cat "$backup/new-image-id")"
  test ! -e compose.http2-lab.yml

  tmp=$(mktemp "$config_dir/.providers-http2-XXXXXXXX")
  trap 'rm -f -- "$tmp"' EXIT
  docker exec -i ddl-bridge /app/.venv/bin/python3 - /config/providers.yaml movix \
    < /server/ddl-bridge-http2-src/scripts/enable-provider-http2.py > "$tmp"
  if ! docker run --rm -i --network none --pull never --entrypoint /app/.venv/bin/python3 "$tag" \
    -c 'import sys,yaml; from ddl_bridge.providers.registry import InstanceConfig; d=yaml.safe_load(sys.stdin.buffer); c=[InstanceConfig.model_validate(p) for p in d["providers"]]; assert sum(p.id=="movix" for p in c)==1 and all(p.allow_http2==(p.id=="movix") for p in c); print("Config commune valide",len(c))' < "$tmp" 2>/dev/null; then
    echo "Validation du YAML commun échouée ; aucune modification active." >&2
    exit 1
  fi

  cat > compose.http2-lab.yml <<EOF
services:
  ddl-bridge:
    image: $tag
    pull_policy: never
EOF
  docker compose -p "$project" -f compose.yml -f compose.http2-lab.yml config -q
  chown --reference="$config_dir/providers.yaml" "$tmp"
  chmod --reference="$config_dir/providers.yaml" "$tmp"
  mv -f -- "$tmp" "$config_dir/providers.yaml"
  docker compose -p "$project" -f compose.yml -f compose.http2-lab.yml \
    up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 90 ddl-bridge
  test "$(docker inspect -f '{{.Image}}' ddl-bridge)" = "$(cat "$backup/new-image-id")"
  docker exec ddl-bridge ddl-bridge healthcheck
  docker exec ddl-bridge /app/.venv/bin/python3 -c 'import h2,httpx,httpcore; print(h2.__version__,httpx.__version__,httpcore.__version__)'
  docker exec -e LOG_LEVEL=DEBUG ddl-bridge ddl-bridge check
)
```

Tout échec stoppe le bloc ; si l'override ou le YAML a déjà été écrit,
suivre le rollback ci-dessous. Le check DEBUG est un processus séparé : les
journaux de protocole apparaissent dans le terminal, sans passer le serveur
en DEBUG. Le statut de chaque fournisseur doit être OK, en particulier FS24,
ZTNews, Wawacity et Movix. Relever les lignes `provider=movix`, host, status,
`http2_requested=True` et `http_version=HTTP/2`. HTTP/1.1 est un repli
ALPN possible, pas une preuve d'HTTP/2. Un 403/429 demeure un refus.

L'éditeur de configuration accepte une structure YAML standard en bloc,
avec `id: movix`, `type: movix` et `config:` sur sa propre ligne.
Si la structure est inhabituelle, il refuse plutôt que de réécrire les
commentaires ou les secrets.

### Contrôle SafeHttp direct (lecture seule)

Pour reproduire spécifiquement le diagnostic fourni, utiliser le client
de l'instance tel que construit par le registre ; ne pas substituer un
transport ou modifier la politique des hôtes. Ce test n'initialise pas les
services du bridge ni RDT et n'affiche aucun résultat de catalogue.

```bash
docker exec -i ddl-bridge /app/.venv/bin/python3 - <<'PY'
import asyncio
from ddl_bridge.config import load_settings
from ddl_bridge.net.http import DomainLimiter
from ddl_bridge.net.safety import GuardedBackend
from ddl_bridge.providers.registry import ProviderRegistry

async def main():
    settings = load_settings()
    registry = ProviderRegistry(DomainLimiter(settings.domain_concurrency))
    try:
        registry.load(settings.config_dir)
        instance = registry.get("movix")
        assert instance is not None and instance.http.allow_http2
        pool = instance.http._client._transport._pool
        assert pool._http1 and pool._http2
        assert isinstance(pool._network_backend, GuardedBackend)
        answer = await instance.http.get(
            "https://api.movix.taxi/api/search?title=catalogue",
            follow_redirects=False,
            max_bytes=2 * 1024 * 1024,
        )
        valid_json = False
        if answer.status == 200 and answer.content_type == "application/json":
            payload = answer.json()
            valid_json = isinstance(payload, dict) and isinstance(payload.get("results"), list)
        print("HTTP", answer.status, answer.http_version,
              "JSON results valide :", valid_json)
        return 0 if answer.status == 200 and answer.http_version == "HTTP/2" and valid_json else 1
    finally:
        await registry.close()

try:
    raise SystemExit(asyncio.run(main()))
except Exception as exc:
    raise SystemExit("Contrôle interrompu : " + type(exc).__name__) from None
PY
```

Le contrôle a une session neuve, sans les en-têtes spécifiques que le plugin
pourrait ajouter. Il ne valide donc pas les autres endpoints. Si l'origine
n'est pas autorisée par le manifeste/la configuration en place, le refus
est normal : ne pas élargir les domaines pour forcer le test. En cas d'absence
de diagnostic lors du vrai `ddl-bridge check`, inspecter le
`/config/providers/movix/provider.py` réellement monté et ses auxiliaires :
ils doivent appeler `self.http` / `context.http`. Leur source n'est pas
dans le dépôt livré ; aucun correctif de plugin n'est présumé.

## 4. Recette Newznab sans grab

Utiliser des titres de test dont vous détenez les droits ou sous licence
libre, et présents dans le catalogue testé. Pour le film, ajouter l'année
au titre si elle est connue ; `year` n'est pas un paramètre Newznab
annoncé par cette révision. La révision normalise `ep=3` et `ep=03`
vers l'entier 3.

```bash
(
  set -euo pipefail
  read -rp "Film autorisé (titre année) : " film
  read -rp "Série autorisée : " series
  read -rp "Saison : " season
  docker exec -i ddl-bridge /app/.venv/bin/python3 - "$film" "$series" "$season" \
    < /server/ddl-bridge-http2-src/scripts/lab-http2-recipe.py
)
```

Le script ne demande aucun NZB, ne montre ni clé ni URL de média et ne
déclenche aucune tâche RDT. Il liste les métadonnées Movix de la première
page, les verdicts de qualification et le rapport de recherche corrélé par
`X-DDL-Request-ID`. Les valeurs de métadonnées absentes restent null.
L'année de film est visible dans le titre, pas comme attribut Newznab
distinct. Une seule source primaire est annoncée par groupe : un résultat
issu d'un autre fournisseur peut masquer un miroir Movix ; une absence de
Movix dans la page ne suffit pas à conclure. Une page partielle, un timeout
ou un catalogue sans contenu autorisé disponible est non concluant.
La dernière réponse HTTP est celle de l'instance (pas un historique par
requête) ; le cache peut éviter tout accès réseau lors du second test.

## 5. Recette RDT séparée, explicitement déclenchée et autorisée

Uniquement après la recette sans grab. Utiliser **deux fichiers de test
dont vous possédez les droits**, avec taille et SHA-256 de référence connus.
Si aucun contenu adapté n'est présent, utiliser un catalogue JSON contrôlé
avec vos propres fichiers hébergés sur un hébergeur pris en charge par RDT.
Ne pas créer de tâche pour un contenu non autorisé.

- Dans Radarr, lancer la recherche interactive du film via l'indexeur
  synchronisé par Prowlarr ; sélectionner explicitement le résultat autorisé,
  un seul grab. Catégorie RDT `radarr`.
- Dans Sonarr, répéter sur l'épisode autorisé ; catégorie `sonarr`.
- Ne pas utiliser de catégorie aléatoire : la livraison du bridge la
  refuserait. Relever l'identifiant de tâche RDT (GUID) dans l'interface
  ou l'appel de détail `/Api/Torrents/Get/{guid}` de RDT.
- Réactiver les transferts pour les deux tâches selon votre fenêtre de
  maintenance ; ne pas relancer des grabs en boucle.

Pour chaque tâche, suivi en lecture seule à l'aide des identifiants RDT déjà
configurés dans le bridge :

```bash
(
  set -euo pipefail
  read -rp "GUID de la tâche RDT : " guid
  read -rp "Catégorie (radarr/sonarr) : " category
  docker exec -i ddl-bridge /app/.venv/bin/python3 - "$guid" "$category" 900 \
    < /server/ddl-bridge-http2-src/scripts/lab-http2-rdt-status.py
)
```

Résultat attendu : `links>0`, `completed=True`, `error=False` pour le même
GUID. Certaines versions RDT affichent Finished plutôt que Completed ;
le champ API `completed` fait foi. Le script ne télécharge rien, ne renvoie
pas les liens et ne crée pas de tâche.

Contrôle sur disque, après téléchargement, pour chaque fichier :

```bash
(
  set -euo pipefail
  read -erp "Chemin exact du fichier reçu : " file
  read -rp "Taille de référence en octets : " expected_size
  read -rp "SHA-256 de référence : " expected_hash
  test -f "$file"
  test "$(stat -c '%s' -- "$file")" = "$expected_size"
  calculated=$(sha256sum -- "$file")
  test "${calculated%% *}" = "${expected_hash,,}"
  printf 'Taille et SHA-256 conformes\n'
)
```

Le hash ne prouve l'intégrité que comparé à une référence connue. En l'absence
de taille/hash de référence, un téléchargement complet reste non démontré
de bout en bout.

## 6. Rollback

À faire si l'image ne démarre pas, si un fournisseur existant régresse, ou
si la recette est jugée non satisfaisante. Cela ne touche ni RDT ni les Arr,
ni le volume de données du bridge. Les paramètres ajoutés après la
sauvegarde dans providers.yaml seraient perdus, donc ne pas modifier la
configuration pendant le test.

```bash
(
  set -euo pipefail
  umask 077
  cd /server/stacks/ddlbridge
  read -erp "Chemin de sauvegarde : " backup
  project=$(cat "$backup/project")
  config_dir=$(cat "$backup/config-path")
  old_tag=$(cat "$backup/old-tag")
  old_id=$(cat "$backup/old-image-id")
  cmp -s compose.yml "$backup/compose.yml"
  if ! docker image inspect "$old_id" >/dev/null 2>&1; then
    sha256sum -c "$backup/image.tar.sha256"
    docker image load -i "$backup/image.tar"
  fi
  test "$(docker image inspect -f '{{.Id}}' "$old_tag")" = "$old_id"
  cat > compose.http2-rollback.yml <<EOF
services:
  ddl-bridge:
    image: $old_tag
    pull_policy: never
EOF
  docker compose -p "$project" -f compose.yml -f compose.http2-rollback.yml config -q
  tmp=$(mktemp "$config_dir/.providers-rollback-XXXXXXXX")
  trap 'rm -f -- "$tmp"' EXIT
  cp -a -- "$backup/config/providers.yaml" "$tmp"
  mv -f -- "$tmp" "$config_dir/providers.yaml"
  docker compose -p "$project" -f compose.yml -f compose.http2-rollback.yml \
    up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 90 ddl-bridge
  test "$(docker inspect -f '{{.Image}}' ddl-bridge)" = "$old_id"
  docker exec ddl-bridge ddl-bridge check
  rm -f compose.http2-lab.yml
)
```

Conserver le backup et l'override de rollback jusqu'à vérification. Le
Compose principal n'a jamais été modifié. Après validation du test, une
modification explicite de l'image dans Dockman sera nécessaire pour
pérenniser l'image de lab ; ne pas faire pointer Dockman vers un tag GHCR
inexistant. Ne pas modifier le nom du projet ou le montage de données.

## Limites de validation

La négociation ALPN a été testée localement avec un vrai serveur TLS H2 et un
serveur H1, un CA de test, GuardedBackend et HostPolicy ; pas d'activité
sur les fournisseurs distants. La suite Python et les imports de production
sont indiqués dans PROGRESS.md. Ici, Docker et le serveur Cockpit sont
inaccessibles : la construction d'image, le digest éventuel, la validation
du Compose réel, la provenance des plugins externes et la recette complète
sur le serveur restent à vérifier. Les commandes de cette note sont des
instructions à exécuter manuellement ; aucune action n'a été exécutée sur
le serveur.
