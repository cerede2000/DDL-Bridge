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

# shellcheck source=common.sh
. "$(cd "$(dirname "$0")" && pwd)/common.sh"

stack="${1:-/server/stacks/ddlbridge}"
cd "$stack" || fail "dossier introuvable : $stack"
use_compose_files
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
  echo "id=$image_id"
  echo "digest=$digest"
  echo "locale=$keep"
  echo "revision=$revision"
  echo "service=$service"
} >"$out/image.txt"

while read -r file; do
  cp -a "$file" "$out/"
done < <(compose_files)
if [ -f .env ]; then cp -a .env "$out/"; fi

running="$(inspect '{{.State.Running}}')"
restart() { if [ "$running" = true ]; then docker compose start "$service" >/dev/null; fi; }
trap restart EXIT # avant l'arrêt : une interruption pendant celui-ci relance aussi
docker compose stop "$service" >/dev/null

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
          say "attention : $name ($path) non copié" >&2
      fi
      ;;
  esac
done <<<"$environment"

[ -f "$out/data/ddl-bridge.sqlite" ] || fail "base absente de la sauvegarde"
[ -z "${BACKUP_RECORD:-}" ] || echo "$(pwd)/$out" >"$BACKUP_RECORD"
say "Sauvegarde : $(pwd)/$out"
say "Image en service : $image_ref"
say "Digest : ${digest:-aucun (image locale)} ; copie locale : $keep"
