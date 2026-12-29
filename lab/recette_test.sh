#!/usr/bin/env bash
# La recette complète avec le VRAI FlareSolverr, sur un réseau sans Internet :
# recherche sur cinq faux sites, rendu par le SDK, reprise sur la même page,
# livraison unique à un DOUBLE de RDT (réponse perdue, second clic, redémarrage).
# Le script Turnstile est un substitut : seul le verdict est simulé.
#   DDL_BRIDGE_IMAGE=… lab/recette_test.sh
# Avec un FlareSolverr déjà en service, sur son réseau Docker :
#   RECETTE_FLARESOLVERR_NETWORK=… RECETTE_FLARESOLVERR_CONTAINER=ddlflaresolverr \
#   DDL_BRIDGE_IMAGE=… lab/recette_test.sh
# Et avec le vrai widget Cloudflare à clé d'essai (ce réseau doit avoir Internet) :
#   RECETTE_TURNSTILE=reel …
set -euo pipefail
cd "$(dirname "$0")/recette"
: "${DDL_BRIDGE_IMAGE:?}"
CONFIG_DIR="$(mktemp -d)"
RDT_PASSWORD="$(head -c 18 /dev/urandom | base64 | tr -d '+/=')"
export DDL_BRIDGE_IMAGE CONFIG_DIR RDT_PASSWORD
mkdir -p "$CONFIG_DIR/providers"
cp config/providers.yaml "$CONFIG_DIR/"
cp -R ../../examples/providers/recette_coquille "$CONFIG_DIR/providers/"
chmod -R a+rX "$CONFIG_DIR" sites.py rdt_double.py
project="ddl-recette-$$"
compose=(docker compose -p "$project" -f compose.yaml)
external="${RECETTE_FLARESOLVERR_NETWORK:-}"
if [ -n "$external" ]; then
  : "${RECETTE_FLARESOLVERR_CONTAINER:?nom du conteneur FlareSolverr}"
  export RECETTE_FLARESOLVERR_URL="${RECETTE_FLARESOLVERR_URL:-http://$RECETTE_FLARESOLVERR_CONTAINER:8191/v1}"
  compose+=(-f compose.external.yaml)
fi
if [ "${RECETTE_TURNSTILE:-}" = reel ]; then
  export TURNSTILE_SCRIPT=https://challenges.cloudflare.com/turnstile/v0/api.js
  # Le filtre du navigateur doit laisser passer le script du widget.
  sed -i 's/^    private_hosts: .*/&\n    domains: [challenges.cloudflare.com]/' "$CONFIG_DIR/providers.yaml"
fi
since="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
finish() {
  local status=$?
  [ "$status" = 0 ] || "${compose[@]}" logs --tail 40 ddl-bridge >&2 || true
  # Seul le volume de ce projet jetable disparaît ; rien d'autre n'est touché.
  "${compose[@]}" down --remove-orphans >/dev/null 2>&1
  docker volume rm "${project}_data" >/dev/null 2>&1 || true
  rm -rf -- "$CONFIG_DIR"
}
trap finish EXIT

"${compose[@]}" up -d --wait --wait-timeout 180
bridge() { "${compose[@]}" exec -T ddl-bridge "$@"; }
keys="$(bridge ddl-bridge keys)"
APIKEY="$(sed -n 's/^Clé Newznab (Prowlarr) : //p' <<<"$keys")"
ADMINKEY="$(sed -n 's/^Clé de diagnostic      : //p' <<<"$keys")"
export APIKEY ADMINKEY
step() {
  "${compose[@]}" exec -T -e APIKEY -e ADMINKEY -e STEP="$1" ddl-bridge /app/.venv/bin/python - <run.py
}
# « ! grep » ne fait pas échouer un script sous « set -e » : d'où cette fonction.
absent() {
  if grep "$@"; then
    echo "présent alors qu'interdit" >&2
    exit 1
  fi
}

# 1. Un navigateur qui exécute vraiment JavaScript, à travers le filtre.
for _ in $(seq 60); do
  report="$(bridge ddl-bridge renderer-test 2>&1)" && break
  sleep 2
done
echo "$report"
[ "$(grep -c '^ok ' <<<"$report")" = 6 ]
grep -q '^ok *javascript' <<<"$report"

# 2. Recherche : le fournisseur appelle le rendu, le rendu appelle FlareSolverr.
absent -q 'demande navigateur' <<<"$("${compose[@]}" logs sites)"
# Aucun débrideur ni hébergeur déclaré : tout vient de RDT Client (mode compatible).
step compatible
step search
sites="$("${compose[@]}" logs sites)"
if [ -n "$external" ]; then
  solver="$(docker logs --since "$since" "$RECETTE_FLARESOLVERR_CONTAINER" 2>&1)"
else
  solver="$("${compose[@]}" logs flaresolverr)"
fi
# La page demandée par le bridge ET par Chrome ; FlareSolverr l'a bien reçue.
grep -q 'demande client /s3/p/stick-s01e02' <<<"$sites"
grep -q 'demande navigateur /s3/p/stick-s01e02' <<<"$sites"
grep -q 'http://s3:8000/s3/p/stick-s01e02' <<<"$solver"
# Ni le lien direct ni la page protégée ne sont confiés au navigateur.
absent -q 'demande navigateur /s3/p/stick-s01e05' <<<"$sites"
absent -q 'demande navigateur /s1/p/stick-s01e02' <<<"$sites"
echo "ok    pages demandées par le bridge puis par Chrome : $(grep -c 'demande navigateur /s./p/' <<<"$sites")"

# 3. Livraison à RDT : réponse perdue, second clic, puis redémarrage.
step deliver
"${compose[@]}" restart ddl-bridge >/dev/null
"${compose[@]}" up -d --wait --wait-timeout 120 >/dev/null
step after-restart
# Un RDT Client qui expose les capacités : l'endpoint natif prend le relais.
step native
"${compose[@]}" restart ddl-bridge >/dev/null
"${compose[@]}" up -d --wait --wait-timeout 120 >/dev/null
step after-native

logs="$("${compose[@]}" logs ddl-bridge)"
# La même édition de bout en bout.
delivered="$(grep -m1 -o 'liens remis à RDT (1) édition=[0-9a-f]* via=[^ ]*' <<<"$logs" || true)"
if [ -z "$delivered" ]; then  # la confirmation est venue de la relecture de RDT
  echo "ok    envoi confirmé par relecture de la tâche"
fi
grep -q 'rendu pour s. édition=[0-9a-f]\{12\} : ok' <<<"$logs"
grep -q 'édition=[0-9a-f]\{12\} phase=recherche : hoster_link' <<<"$logs"
grep -q 'édition=[0-9a-f]\{12\} phase=remise : hoster_link' <<<"$logs"
absent -qF "$APIKEY" <<<"$logs"
absent -qF "$ADMINKEY" <<<"$logs"
absent -qF "$RDT_PASSWORD" <<<"$logs"
absent -qF 'hoster.invalid/' <<<"$logs"
absent -qF 'compte-fictif' <<<"$logs"
absent -qE ' (ERROR|Traceback)' <<<"$logs"
echo "recette : OK"
