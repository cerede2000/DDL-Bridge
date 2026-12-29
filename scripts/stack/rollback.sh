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
# Un tag par commit ne bouge pas : le garder, plus lisible, s'il désigne
# toujours la même image.
reference="$(value image)"
saved_id="$(value id)"
if [ -n "$saved_id" ] && [[ "$reference" == *:sha-* ]] &&
  [ "$(docker image inspect --format '{{.Id}}' "$reference" 2>/dev/null || true)" = "$saved_id" ]; then
  image="$reference"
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
use_compose_files
cid="$(docker compose ps -aq "$service" | head -n1)"
[ -n "$cid" ] || fail "aucun conteneur pour le service « $service »"
# Vérifié avant tout arrêt, avec le Python de l'image en service.
trap discard_plan EXIT
plan_image "$(docker inspect --format '{{.Image}}' "$cid")" "$image"
mount_of() {
  docker inspect --format \
    "{{range .Mounts}}{{if eq .Destination \"$1\"}}{{if eq .Type \"volume\"}}{{.Name}}{{else}}{{.Source}}{{end}}{{end}}{{end}}" \
    "$cid"
}
config_mount="$(mount_of /config)"
data_mount="$(mount_of /data)"
[ -n "$config_mount" ] && [ -n "$data_mount" ] || fail "montages /config ou /data introuvables"

# La configuration des fournisseurs telle qu'elle sera après le retour : un champ
# ou un manifeste plus récent ferait ignorer le fournisseur et retirer ses
# releases. Chaque instance active est donc relue par l'image d'avant : champs,
# réglages du type et manifeste, plugins compris. Seuls les noms sont affichés.
providers_check='import importlib, pathlib, sys, yaml
from pydantic import ValidationError
from ddl_bridge.providers import registry
from ddl_bridge.sdk.manifest import ProviderManifest
root = pathlib.Path("/c")
path = root / "providers.yaml"
if not path.is_file():
    sys.exit()
def names(error):
    return ", ".join(".".join(map(str, e["loc"])) for e in error.errors())
try:
    document = yaml.safe_load(path.read_bytes()) or {}
except Exception as error:
    sys.exit("providers.yaml illisible : " + type(error).__name__)
# Une version sans groupes refuse tout le document qui en contient.
known = {"providers"} | ({"groups"} if hasattr(registry, "GroupConfig") else set())
if extra := sorted(set(document) - known):
    sys.exit("champs refusés : " + ", ".join(map(str, extra)))
failures = []
for position, entry in enumerate(document.get("providers") or []):
    name = entry.get("id", position) if isinstance(entry, dict) else position
    try:
        conf = registry.InstanceConfig.model_validate(entry)
        if not conf.enabled:
            continue
        builtin = conf.type in registry.BUILTIN_TYPES
        directory = registry.BUILTIN_DIR / conf.type if builtin else root / "providers" / conf.type
        manifest = ProviderManifest.load(directory / "manifest.yaml")
        if builtin:
            module = "ddl_bridge.providers.builtin." + conf.type + ".provider"
            cls = getattr(importlib.import_module(module), manifest.entrypoint.partition(":")[2])
        elif conf.trusted:
            cls = registry._load_class(directory, manifest.entrypoint, "retour_" + str(position))
        else:
            continue
        cls.config_model.model_validate(conf.config)
    except ValidationError as error:
        failures.append(f"{name} : champs refusés : {names(error)}")
    except Exception as error:
        failures.append(f"{name} : {type(error).__name__}")
if failures:
    sys.exit("; ".join(failures))'
# Absent de la sauvegarde, le fichier actuel reste en place.
checked="$config_mount"
if [ -n "$with_config" ] && [ -f "$backup/config/providers.yaml" ]; then
  checked="$backup/config"
fi
docker run --rm --network none --user 0 --cap-drop ALL --cap-add DAC_READ_SEARCH --read-only \
  -e PYTHONDONTWRITEBYTECODE=1 -v "$checked:/c:ro" --entrypoint python "$image" -c "$providers_check" ||
  fail "l'image d'avant ne sait pas lire providers.yaml (search_language, groups, search_titles ou un plugin plus récent par exemple) : retirez ces champs, remettez l'ancien plugin ou relancez avec --with-config ; rien n'a été modifié"

# Dossier de profils dédié : seulement si l'image d'avant sait le lire.
environment="$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$cid")"
profiles_dir="$(sed -n 's/^PROFILES_DIR=//p' <<<"$environment")"
profiles_mount=""
if [ -n "$profiles_dir" ] &&
  docker run --rm --network none --entrypoint python "$image" -c \
    "from ddl_bridge.config import Settings; raise SystemExit('profiles_dir' not in Settings.model_fields)" \
    >/dev/null 2>&1; then
  profiles_mount="$(mount_of "${profiles_dir%/}")"
  [ -n "$profiles_mount" ] || fail "montage $profiles_dir introuvable ; rien n'a été modifié"
fi

# Le service reste arrêté depuis la sauvegarde jusqu'à la fin : rien ne peut être
# créé entre les deux.
options=("${@:2}")
step=sauvegarde
resume() {
  discard_plan
  case "$step" in
    sauvegarde) docker compose start "$service" >/dev/null || true ;;
    restauration)
      say "Retour interrompu : le service est arrêté. Corrigez la cause puis relancez" >&2
      say "  bash $here/rollback.sh $backup ${*}" >&2
      ;;
  esac
}
trap 'resume "${options[@]}"' EXIT
trap '' HUP PIPE
docker compose stop "$service" >/dev/null
SERVICE="$service" bash "$here/backup.sh" "$PWD"
step=restauration

# Un conteneur jetable écrit dans les montages, sans sudo sur l'hôte.
inside() {
  local mounts=(-v "$config_mount:/cible-config" -v "$data_mount:/cible-data")
  [ -z "$profiles_mount" ] || mounts+=(-v "$profiles_mount:/cible-profils")
  docker run --rm --network none --user 0 --entrypoint sh \
    "${mounts[@]}" -v "$backup:/sauvegarde:ro" "$image" -ec "$1"
}
if [ -n "$with_database" ]; then
  say "Restauration de la base : ce qui a été créé depuis la sauvegarde est perdu."
  # Tout copier à côté avant de remplacer : un disque plein ne laisse pas une
  # base tronquée.
  # shellcheck disable=SC2016 # exécuté dans le conteneur
  inside 'cd /cible-data
    rm -f restauration.tmp*
    for suffix in "" -wal; do
      source="/sauvegarde/data/ddl-bridge.sqlite$suffix"
      [ ! -f "$source" ] || cp "$source" "restauration.tmp$suffix"
    done
    [ -s restauration.tmp ]
    chown 10001:10001 restauration.tmp*
    rm -f ddl-bridge.sqlite ddl-bridge.sqlite-wal ddl-bridge.sqlite-shm
    [ ! -f restauration.tmp-wal ] || mv restauration.tmp-wal ddl-bridge.sqlite-wal
    mv restauration.tmp ddl-bridge.sqlite'
fi
if [ -n "$with_config" ]; then
  inside "cp -R /sauvegarde/config/. /cible-config/"
fi
# Le profil en dernier, là où l'ancienne version le lira.
aside() {
  inside "[ ! -f $1/profiles.yaml ] || mv $1/profiles.yaml $1/profiles.yaml.nouveau"
}
if [ -n "$profiles_mount" ] && [ "$saved" = "$backup/profiles" ]; then
  inside "cat /sauvegarde/profiles/profiles.yaml >/cible-profils/profiles.yaml
    chown 10001:10001 /cible-profils/profiles.yaml"
else
  # Sinon un profil récent du dossier dédié resterait prioritaire.
  [ -z "$profiles_mount" ] || aside /cible-profils
  if [ -f "$saved/profiles.yaml" ]; then
    inside "cat /sauvegarde/${saved#"$backup"/}/profiles.yaml >/cible-config/profiles.yaml"
  else
    aside /cible-config
  fi
fi
apply_image "$image"
step=demarrage
start_and_check "$image" || fail "le service d'avant n'est pas sain : « docker compose logs $service »"
say "Retour effectué. L'état d'avant le retour est dans la dernière « sauvegarde-… »."
