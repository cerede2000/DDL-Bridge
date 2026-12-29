#!/usr/bin/env bash
# Sauvegarde puis mise à jour du seul service ddl-bridge.
#   bash update.sh <image> [dossier de la pile]
#   bash update.sh ghcr.io/cerede2000/ddl-bridge-fr:sha-xxxxxxx
#
# La ligne « image: » du fichier Compose qui désigne ddl-bridge est remplacée par
# l'image demandée ; aucun fichier .env n'est nécessaire.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=common.sh
. "$here/common.sh"

image="${1:-}"
[ -n "$image" ] || fail "usage : bash update.sh <image> [dossier de la pile]"
stack="${2:-/server/stacks/ddlbridge}"
docker pull "$image" >/dev/null || fail "image introuvable : $image (rien n'a été modifié)"
cd "$stack" || fail "dossier introuvable : $stack"
use_compose_files
check_image_line
SERVICE="$service" bash "$here/backup.sh" "$PWD"
set_image "$image"
start_and_check
