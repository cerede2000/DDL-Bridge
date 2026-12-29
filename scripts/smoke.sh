#!/usr/bin/env bash
# Essai de bout en bout de l'image avec le catalogue de démonstration.
#   scripts/smoke.sh            (construit les sources présentes, puis nettoie)
#   DDL_BRIDGE_IMAGE=… scripts/smoke.sh   (essaie une image déjà construite)
set -euo pipefail
cd "$(dirname "$0")/.."

export BRIDGE_HOST_PORT="${BRIDGE_HOST_PORT:-18787}" MEDIA_HOST_PORT="${MEDIA_HOST_PORT:-18788}"
export CONFIG_PATH="${CONFIG_PATH:-./config}"
compose=(docker compose -p ddl-bridge-smoke -f compose.yaml -f compose.test.yaml)
trap '"${compose[@]}" down -v --remove-orphans >/dev/null 2>&1' EXIT

# Sans image imposée, on construit : sinon Compose tirerait l'image publiée et
# l'essai porterait sur elle au lieu des sources.
if [ -z "${DDL_BRIDGE_IMAGE:-}" ]; then
  export DDL_BRIDGE_IMAGE=ddl-bridge-fr:smoke
  REVISION="$(git rev-parse HEAD)"
  export REVISION
  "${compose[@]}" build ddl-bridge
  label="$(docker image inspect "$DDL_BRIDGE_IMAGE" \
    --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')"
  [ "$label" = "$REVISION" ]
fi

"${compose[@]}" up -d --wait --wait-timeout 90
base="http://127.0.0.1:${BRIDGE_HOST_PORT}"
# « ! grep » ne fait pas échouer un script sous « set -e » : d'où cette fonction.
absent() {
  if grep "$@"; then
    echo "présent alors qu'interdit" >&2
    exit 1
  fi
}
get() { curl --noproxy '*' -fsS "$@"; }

"${compose[@]}" exec -T ddl-bridge test -s /app/LICENSE -a -s /app/THIRD_PARTY_NOTICES.md
"${compose[@]}" exec -T ddl-bridge /app/.venv/bin/python3 -c 'import h2, httpx, httpcore; print("h2", h2.__version__, "httpx", httpx.__version__, "httpcore", httpcore.__version__)'
grep -q '"ok"' <<<"$(get "$base/healthz")"
grep -q ready <<<"$(get "$base/readyz")"
keys="$("${compose[@]}" exec -T ddl-bridge ddl-bridge keys)"
apikey="$(sed -n 's/^Clé Newznab (Prowlarr) : //p' <<<"$keys")"
manifest="$(sed -n 's/^Manifeste Stremio      : //p' <<<"$keys")"
token="$(awk -F/ '{print $(NF-1)}' <<<"$manifest")"

grep -q '<caps>' <<<"$(get "$base/api?t=caps&apikey=$apikey")"
results="$(get "$base/api?t=movie&imdbid=1727587&apikey=$apikey")"
grep -q 'Sintel.2010' <<<"$results"
grep -q '"stream"' <<<"$(get "$base/$token/manifest.json")"
grep -q 'Sintel.2010' <<<"$(get "$base/$token/stream/movie/tt1727587.json")"

# Le NZB de liaison ne contient aucun lien de média.
nzb_url="$(grep -o '<enclosure url="[^"]*"' <<<"$results" | head -1 | cut -d'"' -f2 |
  sed "s#http://ddl-bridge:8787#$base#; s/&amp;/\&/g")"
nzb="$(get "$nzb_url")"
grep -q 'x-ddl-post' <<<"$nzb"
absent -q '\.mp4' <<<"$nzb"

# Console : page servie, données réservées à la clé, commit de l'image annoncé.
adminkey="$(sed -n 's/^Clé de diagnostic      : //p' <<<"$keys")"
grep -q 'login-form' <<<"$(get "$base/admin/")"
grep -q 'textContent' <<<"$(get "$base/admin/static/app.js")"
[ "$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' "$base/admin/api/dashboard")" = 401 ]
grep -q '"database":{"ok":true' <<<"$(get -H "X-Api-Key: $adminkey" "$base/admin/api/dashboard")"
label="$(docker image inspect "$DDL_BRIDGE_IMAGE" \
  --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')"
grep -qF "\"revision\":\"$label\"" <<<"$(get "$base/version")"

logs="$("${compose[@]}" logs ddl-bridge)"
absent -qF "$apikey" <<<"$logs"
absent -qF "$token" <<<"$logs"
absent -qF "$adminkey" <<<"$logs"
absent -qE ' (ERROR|Traceback)' <<<"$logs"
echo "smoke : OK"
