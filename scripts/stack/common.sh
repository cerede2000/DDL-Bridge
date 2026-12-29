# Fonctions communes à backup.sh, update.sh et rollback.sh. Se lance depuis le
# dossier de la pile.
# shellcheck shell=bash
service="${SERVICE:-ddl-bridge}"

fail() { echo "ERREUR : $*" >&2; exit 1; }

# Reprend les fichiers Compose avec lesquels le conteneur a été créé : sans cela
# un « -f compose.profiles.yaml » serait perdu à la recréation.
use_compose_files() {
  [ -z "${COMPOSE_FILE:-}" ] || return 0
  local cid files file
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

compose_files() {
  local file
  if [ -n "${COMPOSE_FILE:-}" ]; then
    tr ':' '\n' <<<"$COMPOSE_FILE"
    return
  fi
  for file in compose.yml compose.yaml docker-compose.yml docker-compose.yaml \
    compose.override.yml compose.override.yaml docker-compose.override.yml; do
    if [ -f "$file" ]; then echo "$file"; fi
  done
}

image_line='^[[:space:]]*image:.*ddl[-_]bridge'

# À appeler avant tout arrêt : la ligne « image: » pourra-t-elle être changée ?
check_image_line() {
  local file
  while read -r file; do
    if grep -qiE "$image_line" "$file"; then return 0; fi
  done < <(compose_files)
  fail "aucune ligne « image: …ddl-bridge… » dans les fichiers Compose ; rien n'a été modifié"
}

# Remplace les lignes « image: …ddl-bridge… » des fichiers Compose.
set_image() {
  local file
  while read -r file; do
    if grep -qiE "$image_line" "$file"; then
      sed -i -E "s|^([[:space:]]*image:[[:space:]]*).*[Dd][Dd][Ll][-_][Bb][Rr][Ii][Dd][Gg][Ee].*$|\1$1|" "$file"
      echo "$file : image = $1"
    fi
  done < <(compose_files)
  local used
  used="$(docker compose config --images "$service")"
  grep -qxF "$1" <<<"$used" ||
    fail "le service « $service » n'utilise pas $1 : corrigez la ligne « image: » à la main, puis « docker compose up -d --no-deps $service »"
}

start_and_check() {
  docker compose up -d --no-deps "$service"
  local cid state=""
  cid="$(docker compose ps -aq "$service" | head -n1)"
  for _ in $(seq 60); do
    state="$(docker inspect --format '{{.State.Health.Status}}' "$cid" 2>/dev/null || true)"
    [ "$state" = healthy ] && break
    sleep 2
  done
  [ "$state" = healthy ] ||
    fail "service non sain : « docker compose logs $service », puis rollback.sh au besoin"
  docker compose exec -T "$service" python -c \
    "import os, urllib.request as u; print(u.urlopen('http://127.0.0.1:%s/version' % (os.environ.get('PORT') or 8787), timeout=5).read().decode())"
}
