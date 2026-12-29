# Fonctions communes à backup.sh, update.sh et rollback.sh. Se lance depuis le
# dossier de la pile ; compose_image.py doit être à côté.
# shellcheck shell=bash
service="${SERVICE:-ddl-bridge}"
tools="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
plan_file="" plan_candidate=""

# Un terminal fermé ne doit pas arrêter un script au milieu d'une opération.
say() { echo "$@" 2>/dev/null || true; }
fail() { say "ERREUR : $*" >&2; exit 1; }

[ -s "$tools/compose_image.py" ] || fail "compose_image.py manque à côté de common.sh ($tools)"

# Reprend les fichiers Compose avec lesquels le conteneur a été créé : sans cela
# un « -f compose.profiles.yaml » serait perdu à la recréation.
use_compose_files() {
  local cid files file list env_files
  cid="$(docker compose ps -aq "$service" | head -n1)"
  [ -n "$cid" ] || return 0
  # De même pour un « --env-file », qu'un gestionnaire de piles peut avoir ajouté.
  env_files="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.environment_file"}}' "$cid")"
  if [ -z "${COMPOSE_ENV_FILES:-}" ] && [ -n "$env_files" ]; then
    IFS=, read -ra list <<<"$env_files"
    for file in "${list[@]}"; do
      [ -f "$file" ] ||
        fail "fichier d'environnement du conteneur introuvable : $file (définir COMPOSE_ENV_FILES pour en choisir d'autres)"
    done
    export COMPOSE_ENV_FILES="$env_files"
  fi
  [ -z "${COMPOSE_FILE:-}" ] || return 0
  files="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$cid")"
  [ -n "$files" ] || return 0
  IFS=, read -ra list <<<"$files"
  for file in "${list[@]}"; do
    [ -f "$file" ] ||
      fail "fichier Compose du conteneur introuvable : $file (définir COMPOSE_FILE pour en choisir d'autres)"
  done
  COMPOSE_FILE="$(IFS=:; echo "${list[*]}")"
  export COMPOSE_FILE
}

# Prévient si le conteneur en service ne vient pas des fichiers tels qu'ils sont.
warn_if_changed() {
  local cid applied now
  cid="$(docker compose ps -aq "$service" | head -n1)"
  [ -n "$cid" ] || return 0
  applied="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.config-hash"}}' "$cid")"
  now="$(docker compose config --hash "$service" 2>/dev/null | awk '{print $2}')" || return 0
  if [ -n "$applied" ] && [ -n "$now" ] && [ "$applied" != "$now" ]; then
    say "ATTENTION : la configuration de « $service » a changé depuis la création du conteneur ;" >&2
    say "ces changements seront appliqués en même temps que l'image." >&2
  fi
}

# Les fichiers Compose de la pile, dans l'ordre où Compose les applique.
compose_files() {
  local file
  if [ -n "${COMPOSE_FILE:-}" ]; then
    tr "${COMPOSE_PATH_SEPARATOR:-:}" '\n' <<<"$COMPOSE_FILE"
    return
  fi
  for file in compose.yaml compose.yml docker-compose.yaml docker-compose.yml; do
    if [ -f "$file" ]; then echo "$file"; break; fi
  done
  for file in compose.override.yaml compose.override.yml docker-compose.override.yml; do
    if [ -f "$file" ]; then echo "$file"; fi
  done
}

# compose_image.py dans un conteneur jetable de l'image $1, sans réseau.
image_tool() {
  docker run --rm -i --network none --user 0 --entrypoint python "$1" \
    -c "$(cat "$tools/compose_image.py")" "${@:2}"
}

discard_plan() { [ -z "$plan_candidate" ] || rm -f "$plan_candidate"; }

# Prépare le fichier Compose où seul le service visé prend l'image $2, et le
# vérifie ; rien n'est changé. $1 : image dont Python sert à le faire.
plan_image() {
  local files file code i candidate after=()
  mapfile -t files < <(compose_files)
  for ((i = ${#files[@]} - 1; i >= 0; i--)); do
    file="${files[i]}"
    candidate="$file.ddl-nouveau"
    rm -f "$candidate"
    cp -p "$file" "$candidate" # mêmes droits : le fichier peut contenir des secrets
    plan_candidate="$candidate"
    code=0
    image_tool "$1" set "$service" "$2" <"$file" >"$candidate" || code=$?
    if [ "$code" = 0 ]; then
      [ -s "$candidate" ] || fail "$file : réécriture vide ; rien n'a été modifié"
      plan_file="$file"
      break
    fi
    rm -f "$candidate"
    plan_candidate=""
    [ "$code" = 3 ] || fail "$file : image non modifiable ; rien n'a été modifié"
  done
  [ -n "$plan_file" ] ||
    fail "aucun fichier Compose ne donne d'« image: » au service « $service » ; rien n'a été modifié"
  for file in "${files[@]}"; do
    if [ "$file" = "$plan_file" ]; then after+=("$plan_candidate"); else after+=("$file"); fi
  done
  {
    COMPOSE_FILE="$(IFS=:; echo "${files[*]}")" docker compose config --format json &&
      printf '\0' &&
      COMPOSE_FILE="$(IFS=:; echo "${after[*]}")" docker compose config --format json
  } | image_tool "$1" check "$service" "$2" ||
    fail "configuration obtenue refusée ; rien n'a été modifié"
}

# Met en place le fichier préparé par plan_image.
apply_image() {
  mv -f "$plan_candidate" "$plan_file"
  plan_candidate=""
  say "$plan_file : image de « $service » = $1"
}

# Recrée le seul service visé avec l'image $1 et attend qu'il soit sain. Rend
# une erreur sans arrêter le script : à l'appelant de décider.
start_and_check() {
  docker compose up -d --no-deps "$service" || return 1
  local cid state="" format='{{if .State.Health}}{{.State.Health.Status}}{{else}}sans-controle:{{.State.Status}}{{end}}'
  cid="$(docker compose ps -aq "$service" | head -n1)"
  [ -n "$cid" ] || return 1
  for _ in $(seq 75); do
    state="$(docker inspect --format "$format" "$cid" 2>/dev/null || true)"
    case "$state" in
      healthy | unhealthy) break ;;
      sans-controle:*)
        sleep 10
        state="$(docker inspect --format '{{.State.Status}}:{{.RestartCount}}' "$cid")"
        [ "$state" != running:0 ] || state=healthy
        break
        ;;
    esac
    sleep 2
  done
  if [ "$state" != healthy ]; then
    say "service « $service » non sain ($state) : « docker compose logs $service »" >&2
    return 1
  fi
  if [ "$(docker inspect --format '{{.Image}}' "$cid")" != "$(docker image inspect --format '{{.Id}}' "$1")" ]; then
    say "le service « $service » n'a pas été recréé avec $1" >&2
    return 1
  fi
  docker compose exec -T "$service" python -c \
    "import os, urllib.request as u; print(u.urlopen('http://127.0.0.1:%s/version' % (os.environ.get('PORT') or 8787), timeout=5).read().decode())" ||
    true
}
