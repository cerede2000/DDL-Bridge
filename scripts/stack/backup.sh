#!/usr/bin/env bash
# Sauvegarde complète d'une pile avant mise à jour.
#   bash backup.sh [dossier de la pile]          (défaut : /server/stacks/ddlbridge)
#
# Dans « <pile>/sauvegarde-AAAAMMJJ-HHMMSS » : image et digest en service,
# fichiers Compose, .env s'il existe, configuration (providers.yaml,
# profiles.yaml, plugins), secrets et base. Le service est arrêté le temps de la
# copie. Rien n'est supprimé.
set -euo pipefail
umask 077

fail() { echo "ERREUR : $*" >&2; exit 1; }

stack="${1:-/server/stacks/ddlbridge}"
service="${SERVICE:-ddl-bridge}"
cd "$stack" || fail "dossier introuvable : $stack"
cid="$(docker compose ps -aq "$service" | head -n1)"
[ -n "$cid" ] || fail "aucun conteneur pour le service « $service » (docker compose up -d d'abord)"

inspect() { docker inspect --format "$1" "$cid"; }
image_id="$(inspect '{{.Image}}')"
image_ref="$(inspect '{{.Config.Image}}')"
digests="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$image_id")"
digest="$(grep -m1 ddl-bridge <<<"$digests" || true)"
revision="$(docker image inspect \
  --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image_id")"
moment="$(date +%Y%m%d-%H%M%S)"
out="sauvegarde-$moment"
[ ! -e "$out" ] || out="$out-$$"
mkdir "$out"
# Étiquette locale : l'image reste disponible même si son tag a bougé.
keep="ddl-bridge-retour:$moment"
docker tag "$image_id" "$keep"
{
  echo "image=$image_ref"
  echo "digest=$digest"
  echo "locale=$keep"
  echo "revision=$revision"
  echo "service=$service"
} >"$out/image.txt"

for file in compose.yml compose.yaml docker-compose.yml docker-compose.yaml \
  compose.override.yml compose.override.yaml .env; do
  if [ -f "$file" ]; then cp -a "$file" "$out/"; fi
done

running="$(inspect '{{.State.Running}}')"
restart() { if [ "$running" = true ]; then docker compose start "$service" >/dev/null; fi; }
docker compose stop "$service" >/dev/null
trap restart EXIT

docker cp -a "$cid:/data" "$out/data"
docker cp "$cid:/config" "$out/config"
environment="$(inspect '{{range .Config.Env}}{{println .}}{{end}}')"
profiles_dir="$(sed -n 's/^PROFILES_DIR=//p' <<<"$environment")"
if [ -n "$profiles_dir" ]; then
  docker cp "$cid:$profiles_dir" "$out/profiles"
fi
# Secrets fournis par fichiers (variables « *_FILE »).
while IFS='=' read -r name path; do
  case "$name" in
    *_FILE)
      if [ -n "$path" ]; then
        mkdir -p "$out/secrets-fichiers"
        docker cp "$cid:$path" "$out/secrets-fichiers/$name" ||
          echo "attention : $name ($path) non copié" >&2
      fi
      ;;
  esac
done <<<"$environment"

[ -f "$out/data/ddl-bridge.sqlite" ] || fail "base absente de la sauvegarde"
echo "Sauvegarde : $(pwd)/$out"
echo "Image en service : $image_ref"
echo "Digest : ${digest:-aucun (image locale)} ; copie locale : $keep"
