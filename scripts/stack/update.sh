#!/usr/bin/env bash
# Sauvegarde puis mise à jour du seul service visé (SERVICE, défaut ddl-bridge).
#   bash update.sh <image> [dossier de la pile]
#   bash update.sh ghcr.io/cerede2000/ddl-bridge-fr:sha-xxxxxxx
#
# Seule la valeur « image: » de ce service change dans le fichier Compose ; le
# reste du fichier et les autres services restent tels quels, et la
# configuration obtenue est vérifiée avant tout arrêt. Aucun fichier .env n'est
# nécessaire. Si le nouveau service n'est pas sain, ou si la mise à jour est
# interrompue avant de l'avoir constaté, l'image et le profil d'avant sont
# rétablis par rollback.sh. Un terminal fermé n'interrompt rien.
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
record="$(mktemp)"
step="" backup=""
# Entre la nouvelle image et le constat qu'elle est saine, toute sortie ramène
# l'image d'avant.
restore() {
  [ "$step" = applique ] || return 0
  step=""
  trap '' INT TERM
  say "Mise à jour non confirmée : retour à l'image précédente." >&2
  SERVICE="$service" bash "$here/rollback.sh" "$backup"
}
trap 'restore || say "retour en échec : « bash $here/rollback.sh $backup »" >&2
  discard_plan; rm -f "$record"' EXIT
trap '' HUP PIPE
trap 'exit 130' INT TERM
warn_if_changed
plan_image "$image" "$image"
SERVICE="$service" BACKUP_RECORD="$record" bash "$here/backup.sh" "$PWD"
backup="$(cat "$record")"
step=applique
apply_image "$image"
if ! start_and_check "$image"; then
  restore || fail "retour en échec : « bash $here/rollback.sh $backup » après correction"
  fail "mise à jour annulée ; l'image d'avant est rétablie"
fi
step=""
