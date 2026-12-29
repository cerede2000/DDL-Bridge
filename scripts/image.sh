#!/usr/bin/env bash
# Construit l'image du commit courant, et de lui seul, puis la vérifie.
#   scripts/image.sh                 → ddl-bridge-fr:sha-xxxxxxx
#   DOCKER_BUILD_ARGS="…" scripts/image.sh   (proxy, certificat)
# Rien n'est envoyé à un registre.
set -euo pipefail
cd "$(dirname "$0")/.."
revision="$(git rev-parse HEAD)"
tag="ddl-bridge-fr:sha-${revision:0:7}"
context="$(mktemp -d)"
trap 'rm -rf -- "$context"' EXIT
# « git archive » : ni fichier non suivi, ni modification non commitée.
git archive "$revision" | tar -x -C "$context"
# shellcheck disable=SC2086 # les arguments facultatifs sont volontairement découpés
docker build ${DOCKER_BUILD_ARGS:-} --build-arg REVISION="$revision" -t "$tag" "$context"

inspect() { docker image inspect "$tag" --format "$1"; }
[ "$(inspect '{{index .Config.Labels "org.opencontainers.image.revision"}}')" = "$revision" ]
[ "$(inspect '{{index .Config.Labels "org.opencontainers.image.source"}}')" \
  = "https://github.com/cerede2000/DDL-Bridge" ]
[ "$(inspect '{{.Config.User}}')" = "10001:10001" ]
# Démarrage, healthcheck, licences et chaîne de démonstration.
DDL_BRIDGE_IMAGE="$tag" scripts/smoke.sh
echo "image vérifiée : $tag ($revision)"
