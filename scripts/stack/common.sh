# Fonctions communes à backup.sh, update.sh et rollback.sh. Se lance depuis le
# dossier de la pile ; compose_image.py doit être à côté.
# shellcheck shell=bash
service="${SERVICE:-ddl-bridge}"
tools="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
plan_file="" plan_candidate=""

fail() { echo "ERREUR : $*" >&2; exit 1; }

# Reprend les fichiers Compose avec lesquels le conteneur a été créé : sans cela
# un « -f compose.profiles.yaml » serait perdu à la recréation.
use_compose_files() {
  [ -z "${COMPOSE_FILE:-}" ] || return 0
  local cid files file list
  cid="$(docker compose ps -aq "$service" | head -n1)"
  [ -n "$cid" ] || return 0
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
  echo "$plan_file : image de « $service » = $1"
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
    echo "service « $service » non sain ($state) : « docker compose logs $service »" >&2
    return 1
  fi
  if [ "$(docker inspect --format '{{.Image}}' "$cid")" != "$(docker image inspect --format '{{.Id}}' "$1")" ]; then
    echo "le service « $service » n'a pas été recréé avec $1" >&2
    return 1
  fi
  docker compose exec -T "$service" python -c \
    "import os, urllib.request as u; print(u.urlopen('http://127.0.0.1:%s/version' % (os.environ.get('PORT') or 8787), timeout=5).read().decode())" ||
    true
}
