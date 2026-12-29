#!/usr/bin/env bash
# Retour à l'image d'une sauvegarde faite par backup.sh.
#   bash rollback.sh <pile>/sauvegarde-… [--with-config] [--with-database]
#
# Par défaut : l'image d'avant (par son digest) et le profiles.yaml sauvegardé,
# que l'ancienne version sait lire. providers.yaml, plugins, secrets, .env et la
# base restent ceux d'aujourd'hui : les remises et les NZB créés depuis la
# sauvegarde sont conservés.
#   --with-config    restaure aussi providers.yaml et les plugins
#   --with-database  restaure aussi la base : TOUT ce qui a été créé depuis la
#                    sauvegarde est perdu. Seulement si la base est abîmée ou si
#                    l'ancienne image refuse de démarrer dessus.
# L'état actuel est sauvegardé avant toute modification.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=common.sh
. "$here/common.sh"

backup="${1:-}"
with_config=""
with_database=""
for option in "${@:2}"; do
  case "$option" in
    --with-config) with_config=1 ;;
    --with-database) with_database=1 ;;
    *) fail "option inconnue : $option" ;;
  esac
done
[ -f "$backup/image.txt" ] || fail "usage : bash rollback.sh <dossier de sauvegarde>"
backup="$(cd "$backup" && pwd)"
stack="$(dirname "$backup")"

value() { sed -n "s/^$1=//p" "$backup/image.txt"; }
service="$(value service)"
digest="$(value digest)"
image="$(value locale)"
if [ -n "$digest" ] && docker pull "$digest" >/dev/null 2>&1; then
  image="$digest"
fi
docker image inspect "$image" >/dev/null 2>&1 || fail "image d'avant introuvable : $image"

# L'ancienne version refuse les champs qu'elle ne connaît pas : vérifier avant
# de toucher à quoi que ce soit.
saved="$backup/config"
[ ! -f "$backup/profiles/profiles.yaml" ] || saved="$backup/profiles"
if [ -f "$saved/profiles.yaml" ]; then
  docker run --rm -i --network none --user 0 --entrypoint python "$image" -c \
    "import sys; from ddl_bridge.profiles import parse_profiles; parse_profiles(sys.stdin.buffer.read())" \
    <"$saved/profiles.yaml" ||
    fail "l'image d'avant ne sait pas lire le profiles.yaml sauvegardé ; rien n'a été modifié"
fi

cd "$stack"
bash "$here/backup.sh" "$stack"
cid="$(docker compose ps -aq "$service" | head -n1)"
[ -n "$cid" ] || fail "aucun conteneur pour le service « $service »"
mount_of() {
  docker inspect --format \
    "{{range .Mounts}}{{if eq .Destination \"$1\"}}{{if eq .Type \"volume\"}}{{.Name}}{{else}}{{.Source}}{{end}}{{end}}{{end}}" \
    "$cid"
}
config_mount="$(mount_of /config)"
data_mount="$(mount_of /data)"
[ -n "$config_mount" ] && [ -n "$data_mount" ] || fail "montages /config ou /data introuvables"
docker compose stop "$service" >/dev/null

# Un conteneur jetable écrit dans les montages, sans sudo sur l'hôte.
inside() {
  docker run --rm --network none --user 0 --entrypoint sh \
    -v "$config_mount:/cible-config" -v "$data_mount:/cible-data" \
    -v "$backup:/sauvegarde:ro" "$image" -c "$1"
}
# L'ancienne version lit /config : y remettre le fichier qu'elle connaissait.
if [ -f "$saved/profiles.yaml" ]; then
  relative="${saved#"$backup"/}"
  inside "cat /sauvegarde/$relative/profiles.yaml >/cible-config/profiles.yaml"
else
  inside "[ ! -f /cible-config/profiles.yaml ] || mv /cible-config/profiles.yaml /cible-config/profiles.yaml.nouveau"
fi
if [ -n "$with_config" ]; then
  inside "cp -R /sauvegarde/config/. /cible-config/"
fi
if [ -n "$with_database" ]; then
  echo "Restauration de la base : ce qui a été créé depuis la sauvegarde est perdu."
  inside "rm -f /cible-data/ddl-bridge.sqlite /cible-data/ddl-bridge.sqlite-wal /cible-data/ddl-bridge.sqlite-shm
    cp -p /sauvegarde/data/ddl-bridge.sqlite* /cible-data/
    chown 10001:10001 /cible-data/ddl-bridge.sqlite*"
fi
set_image "$image"
start_and_check
echo "Retour effectué. L'état d'avant le retour est dans la dernière « sauvegarde-… »."
