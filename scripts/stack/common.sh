# Fonctions communes à update.sh et rollback.sh. Se lance depuis le dossier de la pile.
# shellcheck shell=bash
service="${SERVICE:-ddl-bridge}"

fail() { echo "ERREUR : $*" >&2; exit 1; }

# Remplace les lignes « image: …ddl-bridge… » du fichier Compose par celle demandée.
set_image() {
  local file
  for file in compose.yml compose.yaml docker-compose.yml docker-compose.yaml; do
    [ -f "$file" ] || continue
    if grep -qE '^[[:space:]]*image:.*ddl-bridge' "$file"; then
      sed -i -E "s|^([[:space:]]*image:[[:space:]]*).*ddl-bridge.*$|\1$1|" "$file"
      echo "$file : image = $1"
      break
    fi
  done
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
    "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8787/version', timeout=5).read().decode())"
}
