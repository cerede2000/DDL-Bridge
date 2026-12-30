#!/usr/bin/env bash
# La remise Stream dans l'image réelle : recherche sans déblocage, ouverture par
# redirection, lecture directe auprès du CDN sans passer par le bridge, même avec
# les anciens réglages de cache et de MediaFlow. Faux AllDebrid, fichier
# synthétique, réseau sans Internet.
#   DDL_BRIDGE_IMAGE=… lab/stream_test.sh
set -euo pipefail
cd "$(dirname "$0")/stream"
: "${DDL_BRIDGE_IMAGE:?}"
CONFIG_DIR="$(mktemp -d)"
FILM_NAME=Film.2020.FRENCH.2160p.WEB.x265-GRP.mkv
FILM_SIZE=$((400 * 1024 * 1024))
export DDL_BRIDGE_IMAGE CONFIG_DIR FILM_NAME FILM_SIZE
cp config/providers.yaml "$CONFIG_DIR/"
cat >"$CONFIG_DIR/catalogue.json" <<JSON
{"version": 1, "releases": [{"id": "m1", "name": "${FILM_NAME%.mkv}", "imdb_id": "tt0000001",
  "links": [{"url": "https://hoster.invalid/stream/$FILM_NAME"}]}]}
JSON
printf 'cle-stream-de-recette' >"$CONFIG_DIR/key"
chmod -R a+rX "$CONFIG_DIR" run.py
project="ddl-stream-$$"
compose=(docker compose -p "$project" -f compose.yaml)
finish() {
  local status=$?
  [ "$status" = 0 ] || "${compose[@]}" logs --tail 40 ddl-bridge >&2 || true
  # Seuls les volumes de ce projet jetable disparaissent ; rien d'autre n'est touché.
  "${compose[@]}" down --remove-orphans >/dev/null 2>&1
  docker volume rm "${project}_data" >/dev/null 2>&1 || true
  rm -rf -- "$CONFIG_DIR"
}
trap finish EXIT

"${compose[@]}" up -d --wait --wait-timeout 180
keys="$("${compose[@]}" exec -T ddl-bridge ddl-bridge keys)"
ADMINKEY="$(sed -n 's/^Clé de diagnostic      : //p' <<<"$keys")"
TOKEN="$(sed -n 's#^Manifeste Stremio      : .*/\([^/]*\)/manifest.json$#\1#p' <<<"$keys")"
: "${ADMINKEY:?}" "${TOKEN:?}"
export ADMINKEY TOKEN
step() {
  "${compose[@]}" exec -T -e ADMINKEY -e TOKEN -e FILM_NAME -e FILM_SIZE -e STEP="$1" \
    ddl-bridge /app/.venv/bin/python - <run.py
}
step first
"${compose[@]}" restart ddl-bridge >/dev/null
"${compose[@]}" up -d --wait --wait-timeout 120 >/dev/null
step after-restart

logs="$("${compose[@]}" logs ddl-bridge)"
for secret in cle-stream-de-recette ancien-mot-de-passe "$TOKEN" "$ADMINKEY" /dl/ hoster.invalid/; do
  if grep -qF -- "$secret" <<<"$logs"; then
    echo "secret ou adresse présent dans les journaux" >&2
    exit 1
  fi
done
if ! grep -qF STREAM_CACHE_ENABLED <<<"$logs"; then
  echo "les anciens réglages ne sont pas signalés" >&2
  exit 1
fi
if grep -qE ' (ERROR|Traceback)' <<<"$logs"; then
  echo "erreur dans les journaux" >&2
  exit 1
fi
[ "$("${compose[@]}" exec -T ddl-bridge id -u)" != 0 ]
echo "recette Stream : OK"
