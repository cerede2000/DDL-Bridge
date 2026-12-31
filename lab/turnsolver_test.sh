#!/usr/bin/env bash
# L'image du bridge face à un vrai turnsolver, sur un réseau sans Internet :
# auto-essai, page derrière une vérification levée par son navigateur jusque
# dans Newznab, page JavaScript sans vérification signalée comme non exécutée,
# destinations refusées, arrêt puis retour du service.
#   DDL_BRIDGE_IMAGE=… [TURNSOLVER_IMAGE=…] lab/turnsolver_test.sh
set -euo pipefail
cd "$(dirname "$0")/turnsolver"
: "${DDL_BRIDGE_IMAGE:?}"
# Image publiée de turnsolver, figée par son empreinte.
TURNSOLVER_IMAGE="${TURNSOLVER_IMAGE:-ghcr.io/cerede2000/turnsolver@sha256:2463d6b127f853f8ae47c7859233b52d2a1f8370fbf42e580dcb48726c4bf481}"
export DDL_BRIDGE_IMAGE TURNSOLVER_IMAGE
chmod -R a+rX config pages.py
compose=(docker compose -f compose.yaml)
finish() {
  local status=$?
  # En cas d'échec, les journaux (sans clés par construction) disent pourquoi.
  [ "$status" = 0 ] || "${compose[@]}" logs --tail 40 ddl-bridge turnsolver >&2 || true
  "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1
}
trap finish EXIT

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
print(urllib.request.urlopen("http://127.0.0.1:8787/api?" + query, timeout=120).read().decode())'
}
dashboard() {
  ADMINKEY="$adminkey" "${compose[@]}" exec -T -e ADMINKEY ddl-bridge /app/.venv/bin/python -c '
import os, urllib.request
request = urllib.request.Request("http://127.0.0.1:8787/admin/api/dashboard",
                                 headers={"X-Api-Key": os.environ["ADMINKEY"]})
print(urllib.request.urlopen(request, timeout=15).read().decode())'
}

# 1. turnsolver prêt, puis auto-essai et domaines déduits.
for _ in $(seq 60); do
  report="$(bridge ddl-bridge renderer-test 2>&1)" && break
  sleep 2
done
echo "$report"
[ "$(grep -c '^ok ' <<<"$report")" = 4 ]
grep -q '^ok *addons' <<<"$report"
grep -q '^rendu autorisé *rendu-lab : pages$' <<<"$report"

# 2. La page derrière une vérification, puis celle sans vérification.
allowed="$(bridge ddl-bridge renderer-test --provider rendu-lab --url http://pages:8000/catalogue)"
grep -q '^ok *rendu-lab' <<<"$allowed"
plain="$(bridge ddl-bridge renderer-test --provider rendu-lab --url http://pages:8000/sans-defi || true)"
echo "$plain"
grep -q 'javascript_non_execute' <<<"$plain"
checked="$(bridge ddl-bridge render-check --provider rendu-lab \
  --url http://pages:8000/catalogue --marker 'data-release="Atelier')"
grep -q '"ok": true' <<<"$checked"

# 2 bis. Destinations refusées. turnsolver n'a pas de filtre réseau : seule
# l'adresse finale du rendu est contrôlée par le bridge.
refused="$(bridge ddl-bridge renderer-test --provider rendu-lab --url http://turnsolver:8191/ || true)"
grep -q 'destination_denied' <<<"$refused"
redirected="$(bridge ddl-bridge renderer-test --provider rendu-lab --url http://pages:8000/redirige || true)"
echo "$redirected"
grep -q 'destination_denied' <<<"$redirected"

# 3. turnsolver arrêté : le bridge reste sain, les autres sources répondent et
# la page non rendue ne donne aucune release.
"${compose[@]}" stop turnsolver >/dev/null
grep -q 'Sintel.2010' <<<"$(search 'Sintel')"
bridge ddl-bridge renderer-test >/dev/null 2>&1 && { echo "essai réussi sans service" >&2; exit 1; }
empty="$(search 'Atelier Lumiere')"
absent -q 'Atelier.Lumiere.2020' <<<"$empty"
grep -q '"ok"' <<<"$(bridge /app/.venv/bin/python -c \
  'import urllib.request as u; print(u.urlopen("http://127.0.0.1:8787/healthz").read().decode())')"

# 4. De retour, sans redémarrer le bridge : l'échec n'a pas été gardé en cache et
# la release écrite par JavaScript arrive dans Newznab.
"${compose[@]}" start turnsolver >/dev/null
for _ in $(seq 60); do
  bridge ddl-bridge renderer-test >/dev/null 2>&1 && break
  sleep 2
done
sleep 3 # au-delà de la courte durée des erreurs (CACHE_TTL_ERROR)
results="$(search 'Atelier Lumiere')"
grep -q 'Atelier.Lumiere.2020' <<<"$results"
grep -q '"rendered":1' <<<"$(dashboard)"

logs="$("${compose[@]}" logs ddl-bridge)"
absent -qF "$apikey" <<<"$logs"
absent -qF "$adminkey" <<<"$logs"
absent -qE ' (ERROR|Traceback)' <<<"$logs"
echo "turnsolver : OK"
