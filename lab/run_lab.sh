#!/usr/bin/env bash
# Banc jetable. « lab/run_lab.sh down » supprime tout.
#   LAB_HTTP_PROXY=http://proxy:3128  si les Arr ont besoin d'un proxy sortant.
set -euo pipefail
cd "$(dirname "$0")/.."
compose=(docker compose -f lab/compose.yaml)
if [ "${1:-}" = down ]; then
  "${compose[@]}" down -v --remove-orphans
  docker network rm ddl-lab >/dev/null 2>&1 || true
  exit 0
fi
docker network inspect ddl-lab >/dev/null 2>&1 || docker network create ddl-lab >/dev/null
# L'image testée est celle des sources présentes, sauf DDL_BRIDGE_IMAGE imposé.
if [ -z "${DDL_BRIDGE_IMAGE:-}" ]; then
  export DDL_BRIDGE_IMAGE=ddl-bridge-fr:lab
  docker build -t "$DDL_BRIDGE_IMAGE" .
fi
# Chaque passage repart de zéro : les assertions comptent les tâches et les envois.
"${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
"${compose[@]}" up -d
python3 lab/setup.py "$@"
