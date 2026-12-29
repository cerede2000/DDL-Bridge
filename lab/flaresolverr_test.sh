#!/usr/bin/env bash
# L'image du bridge face à un vrai FlareSolverr, sur un réseau sans Internet :
# auto-essai, rendu par le SDK jusque dans Newznab, domaine refusé, arrêt puis
# retour du service.
#   DDL_BRIDGE_IMAGE=… lab/flaresolverr_test.sh
set -euo pipefail
cd "$(dirname "$0")/flaresolverr"
: "${DDL_BRIDGE_IMAGE:?}"
export DDL_BRIDGE_IMAGE
chmod -R a+rX config pages.py
compose=(docker compose -f compose.yaml)
trap '"${compose[@]}" down -v --remove-orphans >/dev/null 2>&1' EXIT

"${compose[@]}" up -d --wait --wait-timeout 180
# « ! grep » ne fait pas échouer un script sous « set -e » : d'où cette fonction.
absent() {
  if grep "$@"; then
    echo "présent alors qu'interdit" >&2
    exit 1
  fi
}
bridge() { "${compose[@]}" exec -T ddl-bridge "$@"; }
keys="$(bridge ddl-bridge keys)"
apikey="$(sed -n 's/^Clé Newznab (Prowlarr) : //p' <<<"$keys")"
adminkey="$(sed -n 's/^Clé de diagnostic      : //p' <<<"$keys")"
# Les clés passent par l'environnement, jamais par la ligne de commande.
search() {
  APIKEY="$apikey" QUERY="$1" "${compose[@]}" exec -T -e APIKEY -e QUERY ddl-bridge \
    /app/.venv/bin/python -c '
import os, urllib.parse, urllib.request
query = urllib.parse.urlencode({"t": "search", "q": os.environ["QUERY"], "apikey": os.environ["APIKEY"]})
print(urllib.request.urlopen("http://127.0.0.1:8787/api?" + query, timeout=90).read().decode())'
}
dashboard() {
  ADMINKEY="$adminkey" "${compose[@]}" exec -T -e ADMINKEY ddl-bridge /app/.venv/bin/python -c '
import os, urllib.request
request = urllib.request.Request("http://127.0.0.1:8787/admin/api/dashboard",
                                 headers={"X-Api-Key": os.environ["ADMINKEY"]})
print(urllib.request.urlopen(request, timeout=15).read().decode())'
}

# 1. FlareSolverr prêt, puis auto-essai complet et domaines déduits.
for _ in $(seq 60); do
  report="$(bridge ddl-bridge renderer-test 2>&1)" && break
  sleep 2
done
echo "$report"
[ "$(grep -c '^ok ' <<<"$report")" = 5 ]
grep -q '^rendu autorisé *rendu-lab : pages$' <<<"$report"

# 2. Le rendu par le SDK, et un domaine que le fournisseur n'a pas.
allowed="$(bridge ddl-bridge renderer-test --provider rendu-lab --url http://pages:8000/catalogue)"
grep -q '^ok *rendu-lab' <<<"$allowed"
refused="$(bridge ddl-bridge renderer-test --provider rendu-lab --url http://flaresolverr:8191/ || true)"
grep -q 'not_allowed' <<<"$refused"

# 3. La release écrite par JavaScript arrive dans Newznab.
results="$(search 'Atelier Lumiere')"
grep -q 'Atelier.Lumiere.2020' <<<"$results"
grep -q '"rendered":' <<<"$(dashboard)"

# 4. FlareSolverr arrêté : le bridge reste sain et les autres sources répondent.
"${compose[@]}" stop flaresolverr >/dev/null
grep -q 'Sintel.2010' <<<"$(search 'Sintel')"
bridge ddl-bridge renderer-test >/dev/null 2>&1 && { echo "essai réussi sans service" >&2; exit 1; }
empty="$(search 'Atelier Lumiere 2020')"
absent -q 'Atelier.Lumiere.2020' <<<"$empty"
grep -q '"ok"' <<<"$(bridge /app/.venv/bin/python -c \
  'import urllib.request as u; print(u.urlopen("http://127.0.0.1:8787/healthz").read().decode())')"

# 5. De retour, sans redémarrer le bridge : l'échec n'a pas été gardé en cache.
"${compose[@]}" start flaresolverr >/dev/null
for _ in $(seq 60); do
  bridge ddl-bridge renderer-test >/dev/null 2>&1 && break
  sleep 2
done
grep -q 'Atelier.Lumiere.2020' <<<"$(search 'Atelier Lumiere 2020')"

logs="$("${compose[@]}" logs ddl-bridge)"
absent -qF "$apikey" <<<"$logs"
absent -qF "$adminkey" <<<"$logs"
absent -qE ' (ERROR|Traceback)' <<<"$logs"
echo "flaresolverr : OK"
