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
docker image inspect ghcr.io/cerede2000/ddl-bridge-fr:test >/dev/null 2>&1 ||
  docker build -t ghcr.io/cerede2000/ddl-bridge-fr:test .
"${compose[@]}" up -d
python3 lab/setup.py "$@"
