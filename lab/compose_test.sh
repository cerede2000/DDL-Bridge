#!/usr/bin/env bash
# scripts/stack sur une pile à plusieurs services : seule l'image du service visé
# change, les autres services ne sont ni modifiés ni recréés.
#   lab/compose_test.sh [ancien commit]        (défaut : 90d7a2c, version 0.2.1)
#   DOCKER_BUILD_ARGS="…" pour un proxy ; le commit courant doit être enregistré.
set -euo pipefail
cd "$(dirname "$0")/.."
repo="$PWD"
old_commit="${1:-90d7a2c}"
registry=localhost:5055
name=ddl-bridge-fr
work="$(mktemp -d)"
export COMPOSE_PROJECT_NAME=ddl-compose-test
cleanup() {
  (cd "$work/stack" 2>/dev/null && docker compose down -v --remove-orphans >/dev/null 2>&1) || true
  docker rm -f ddl-compose-registry >/dev/null 2>&1 || true
  rm -rf -- "$work" 2>/dev/null || true
}
trap cleanup EXIT
ok() { echo "ok   $*"; }

build() { # commit, étiquette
  local context="$work/src-$2"
  mkdir -p "$context"
  git archive "$1" | tar -x -C "$context"
  # shellcheck disable=SC2086
  docker build -q ${DOCKER_BUILD_ARGS:-} --build-arg REVISION="$(git rev-parse "$1")" \
    -t "$registry/$name:$2" "$context" >/dev/null
}
build "$old_commit" sha-avant
build HEAD sha-apres
# Une version qui démarre mais ne devient jamais saine.
printf 'FROM %s\nHEALTHCHECK --interval=2s --retries=2 CMD ["false"]\n' "$registry/$name:sha-apres" |
  docker build -q -t "$registry/$name:sha-malade" - >/dev/null
# Une version qui reste longtemps « en démarrage », pour l'interrompre.
printf 'FROM %s\nHEALTHCHECK --start-period=300s --interval=60s CMD ["false"]\n' "$registry/$name:sha-apres" |
  docker build -q -t "$registry/$name:sha-lente" - >/dev/null
docker run -d --name ddl-compose-registry -p 127.0.0.1:5055:5000 registry:2 >/dev/null
sleep 2
for tag in sha-avant sha-apres sha-malade sha-lente; do
  docker push -q "$registry/$name:$tag" >/dev/null
done

stack="$work/stack"
mkdir -p "$stack/config" "$stack/config-essai"
chmod 755 "$work" "$stack" "$stack/config" "$stack/config-essai"
cat >"$stack/compose.yml" <<YAML
# Pile d'essai. Ce commentaire doit survivre.
services:
  ddl-bridge:
    image: $registry/$name:sha-avant   # version en service
    environment:
      DEMO: "true"   # variables directement dans le fichier
      DEMO_MEDIA_URL: http://media:8080
      ADMIN_API_KEY: "secret-d-essai: # [avec] {signes}"
    volumes:
      - data:/data
      - ./config:/config:ro
  ddl-bridge-essai:
    image: $registry/$name:sha-avant
    environment: {DEMO: "true"}
    volumes:
      - data-essai:/data
      - ./config-essai:/config:ro
  # Un voisin sans rapport.
  media:
    image: $registry/$name:sha-avant
    entrypoint: [python, -m, ddl_bridge.testing.media_server, --port, "8080"]
    healthcheck: {disable: true}
volumes:
  data:
  data-essai:
YAML
cat >"$stack/compose.override.yml" <<'YAML'
services:
  ddl-bridge:
    labels:
      essai.complement: "oui"
YAML
chmod 600 "$stack/compose.yml"
cp -p "$stack/compose.yml" "$work/original.yml"
cp "$stack/compose.override.yml" "$work/original.override.yml"
cd "$stack"
docker compose up -d --quiet-pull

container() { docker compose ps -aq "$1"; }
others() { echo "$(container ddl-bridge-essai) $(container media)"; }
image_of() { docker inspect -f '{{.Config.Image}}' "$(container "$1")"; }
healthy() {
  for _ in $(seq 60); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$(container "$1")")" = healthy ] && return
    sleep 2
  done
  docker compose logs "$1" | tail -20
  return 1
}
healthy ddl-bridge
healthy ddl-bridge-essai
neighbours="$(others)"
changed_lines() { diff "$work/original.yml" compose.yml | grep '^[<>]' || true; }

bash "$repo/scripts/stack/update.sh" "$registry/$name:sha-apres" "$stack" >"$work/update.log" 2>&1 ||
  { cat "$work/update.log"; exit 1; }
[ "$(changed_lines | wc -l)" = 2 ]
grep -qF "    image: $registry/$name:sha-apres   # version en service" compose.yml
cmp compose.override.yml "$work/original.override.yml"
if grep -q ATTENTION "$work/update.log"; then
  echo "avertissement à tort : rien n'avait changé" >&2
  exit 1
fi
[ "$(stat -c %a compose.yml)" = 600 ]
[ "$(others)" = "$neighbours" ]
[ "$(image_of ddl-bridge)" = "$registry/$name:sha-apres" ]
[ "$(docker inspect -f '{{index .Config.Labels "essai.complement"}}' "$(container ddl-bridge)")" = oui ]
ok "mise à jour : une seule ligne changée, voisins intacts, fichier complémentaire repris"

first="$(find "$stack" -maxdepth 1 -name 'sauvegarde-*' | sort | head -n1)"
sleep 1
bash "$repo/scripts/stack/rollback.sh" "$first" >"$work/rollback.log" 2>&1 ||
  { cat "$work/rollback.log"; exit 1; }
cmp compose.yml "$work/original.yml"
[ "$(others)" = "$neighbours" ]
[ "$(image_of ddl-bridge)" = "$registry/$name:sha-avant" ]
healthy ddl-bridge
ok "retour arrière : fichier identique à l'original, tag précédent, voisins intacts"

sleep 1
before="$(container ddl-bridge)"
if bash "$repo/scripts/stack/update.sh" "$registry/$name:sha-malade" "$stack" >"$work/malade.log" 2>&1; then
  echo "la version malade aurait dû être refusée" >&2
  exit 1
fi
grep -q "mise à jour annulée" "$work/malade.log" || { cat "$work/malade.log"; exit 1; }
cmp compose.yml "$work/original.yml"
[ "$(image_of ddl-bridge)" = "$registry/$name:sha-avant" ]
[ "$(others)" = "$neighbours" ]
healthy ddl-bridge
ok "version jamais saine : retour automatique, pile comme avant"

sleep 1
bash "$repo/scripts/stack/update.sh" "$registry/$name:sha-apres" "$stack" >/dev/null 2>&1
neighbours="$(others)"
current="$(container ddl-bridge)"
# Le second exemplaire se met à jour seul.
SERVICE=ddl-bridge-essai bash "$repo/scripts/stack/update.sh" "$registry/$name:sha-apres" "$stack" >"$work/essai.log" 2>&1 ||
  { cat "$work/essai.log"; exit 1; }
[ "$(container ddl-bridge)" = "$current" ]
[ "$(container media)" = "${neighbours#* }" ]
[ "$(image_of ddl-bridge-essai)" = "$registry/$name:sha-apres" ]
[ "$(changed_lines | wc -l)" = 4 ]
ok "second exemplaire (SERVICE) mis à jour seul"

# Interrompue avant de savoir si la nouvelle version est saine : retour.
sleep 1
cp -p compose.yml "$work/courant.yml"
running="$(image_of ddl-bridge)"
neighbours="$(others)"
wait_for() { # commande, qui doit réussir avant trois minutes
  for _ in $(seq 180); do
    if eval "$1"; then return 0; fi
    sleep 1
  done
  echo "jamais obtenu : $1" >&2
  return 1
}
restored() {
  cmp -s compose.yml "$work/courant.yml" && [ "$(image_of ddl-bridge 2>/dev/null)" = "$running" ] &&
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$(container ddl-bridge)" 2>/dev/null)" = healthy ]
}
setsid bash "$repo/scripts/stack/update.sh" "$registry/$name:sha-lente" "$stack" >"$work/lente.log" 2>&1 &
group=$!
# shellcheck disable=SC2016 # évalué par wait_for
wait_for '[ "$(image_of ddl-bridge 2>/dev/null)" = "$registry/$name:sha-lente" ]'
kill -TERM -- "-$group"
wait "$group" || true
restored || { cat "$work/lente.log"; exit 1; }
[ "$(others)" = "$neighbours" ]
ok "interruption pendant le démarrage : image d'avant rétablie"

# Terminal fermé (onglet Cockpit) : la mise à jour va au bout, ici jusqu'au retour.
sleep 1
setsid script -qfec "bash '$repo/scripts/stack/update.sh' '$registry/$name:sha-malade' '$stack'" \
  /dev/null >/dev/null 2>&1 </dev/null &
terminal=$!
# shellcheck disable=SC2016 # évalué par wait_for
wait_for '! cmp -s compose.yml "$work/courant.yml"'
kill -KILL "$terminal"
wait "$terminal" 2>/dev/null || true
wait_for '! pgrep -f "scripts/stack/.*sha-malade|scripts/stack/rollback.sh" >/dev/null'
restored
[ "$(others)" = "$neighbours" ]
ok "terminal fermé : mise à jour menée à son terme, image d'avant rétablie"

# Modifiée sans avoir été déployée : prévenir que cela partira avec l'image.
sleep 1
cp compose.override.yml "$work/override.courant.yml"
printf '      essai.ajout: "oui"\n' >>compose.override.yml
bash "$repo/scripts/stack/update.sh" "$registry/$name:sha-apres" "$stack" >"$work/ajout.log" 2>&1 ||
  { cat "$work/ajout.log"; exit 1; }
grep -q ATTENTION "$work/ajout.log" || { cat "$work/ajout.log"; exit 1; }
cp "$work/override.courant.yml" compose.override.yml
docker compose up -d --no-deps ddl-bridge >/dev/null 2>&1
healthy ddl-bridge
neighbours="$(others)"
ok "configuration non déployée : signalée avant la mise à jour"

# Une image partagée par ancre : refus avant toute sauvegarde ou recréation.
cp -p compose.yml "$work/courant.yml"
sed -i "s|^    image: $registry/$name:sha-apres   # version en service|    image: \&img $registry/$name:sha-apres|" compose.yml
sed -i "0,/^    image: $registry\/$name:sha-apres\$/s||    image: *img|" compose.yml
grep -q 'image: \*img' compose.yml
cp compose.yml "$work/ancre.yml"
saved="$(find "$stack" -maxdepth 1 -name 'sauvegarde-*' | wc -l)"
before="$(container ddl-bridge) $(others)"
if bash "$repo/scripts/stack/update.sh" "$registry/$name:sha-avant" "$stack" >"$work/ancre.log" 2>&1; then
  echo "une image partagée par ancre aurait dû être refusée" >&2
  exit 1
fi
grep -q "rien n'a été modifié" "$work/ancre.log" || { cat "$work/ancre.log"; exit 1; }
cmp compose.yml "$work/ancre.yml"
[ "$(container ddl-bridge) $(others)" = "$before" ]
[ "$(find "$stack" -maxdepth 1 -name 'sauvegarde-*' | wc -l)" = "$saved" ]
[ ! -e compose.yml.ddl-nouveau ]
ok "validation refusée : aucun fichier changé, aucun conteneur recréé"
echo "essai Compose : OK"
