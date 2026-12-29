#!/usr/bin/env bash
# Mise à jour puis retour arrière d'une pile jetable avec scripts/stack/*.sh.
#   lab/rollback_test.sh [ancien commit]        (défaut : 270489f, sans PROFILES_DIR)
#   DOCKER_BUILD_ARGS="…" pour un proxy ; le commit courant doit être enregistré.
set -euo pipefail
cd "$(dirname "$0")/.."
repo="$PWD"
old_commit="${1:-270489f}"
registry=localhost:5055
project=ddl-rollback-test
work="$(mktemp -d)"
export COMPOSE_PROJECT_NAME="$project"
cleanup() {
  (cd "$work/stack" 2>/dev/null && docker compose down -v --remove-orphans >/dev/null 2>&1) || true
  docker rm -f ddl-rollback-registry >/dev/null 2>&1 || true
  rm -rf -- "$work" 2>/dev/null || true
}
trap cleanup EXIT

build() { # commit, étiquette
  local context="$work/src-$2"
  mkdir -p "$context"
  git archive "$1" | tar -x -C "$context"
  # shellcheck disable=SC2086
  docker build -q ${DOCKER_BUILD_ARGS:-} --build-arg REVISION="$(git rev-parse "$1")" \
    -t "$registry/ddl-bridge-fr:$2" "$context" >/dev/null
}
build "$old_commit" avant
build HEAD apres
docker run -d --name ddl-rollback-registry -p 127.0.0.1:5055:5000 registry:2 >/dev/null
sleep 2
for tag in avant apres; do
  docker push -q "$registry/ddl-bridge-fr:$tag" >/dev/null
done
# « test » : une étiquette qui bouge, comme sur une vraie pile.
docker tag "$registry/ddl-bridge-fr:avant" "$registry/ddl-bridge-fr:test"
docker push -q "$registry/ddl-bridge-fr:test" >/dev/null

stack="$work/stack"
mkdir -p "$stack/config"
chmod 755 "$work" "$stack" "$stack/config"
printf '# profils historiques\nprofiles:\n  arr:\n    require_french_audio: false\n' \
  >"$stack/config/profiles.yaml"
chmod 644 "$stack/config/profiles.yaml"
cat >"$stack/compose.yml" <<YAML
services:
  ddl-bridge:
    image: $registry/ddl-bridge-fr:test
    read_only: true
    tmpfs: [/tmp]
    environment:
      DEMO: "true"
      DEMO_MEDIA_URL: http://media:8080
      CONFIG_RELOAD_SECONDS: "1"
    volumes:
      - data:/data
      - ./config:/config:ro
    depends_on: [media]
  media:
    image: $registry/ddl-bridge-fr:avant
    entrypoint: [python, -m, ddl_bridge.testing.media_server, --port, "8080"]
    healthcheck: {disable: true}
volumes:
  data:
YAML
cp "$stack/config/profiles.yaml" "$work/profiles.historiques"
cd "$stack"
docker compose up -d --quiet-pull
wait_healthy() {
  for _ in $(seq 60); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q ddl-bridge)")" = healthy ] && return
    sleep 2
  done
  docker compose logs ddl-bridge | tail -30
  return 1
}
wait_healthy

# Dans le conteneur : recherche, NZB, état de la base, secrets.
inside() { docker compose exec -T ddl-bridge python - "$@"; }
probe() {
  inside "$@" <<'PY'
import hashlib, json, pathlib, sqlite3, sys, urllib.request, xml.etree.ElementTree as ET
data = pathlib.Path("/data")
key = (data / "secrets" / "newznab_api_key").read_text().strip()
base = "http://127.0.0.1:8787"
def get(path):
    with urllib.request.urlopen(base + path, timeout=30) as response:
        return response.read()
what = sys.argv[1]
imdb = sys.argv[2] if what == "grab" else "1727587"
items = ET.fromstring(get(f"/api?t=movie&imdbid={imdb}&apikey={key}")).findall("channel/item")
assert items, "aucun résultat"
if what == "guids":
    print(json.dumps([i.findtext("guid") for i in items]))
elif what == "grab":
    url = items[0].find("enclosure").get("url")
    path = url.split("8787", 1)[1]
    assert b"x-ddl-post" in get(path)
    print(path)
elif what == "nzb":
    assert b"x-ddl-post" in get(sys.argv[2])
    print("ok")
elif what == "state":
    db = sqlite3.connect(f"file:{data}/ddl-bridge.sqlite?mode=ro", uri=True)
    print(json.dumps({
        "releases": sorted(r[0] for r in db.execute("SELECT id FROM releases")),
        "posts": sorted(db.execute("SELECT post_url, profile, release_id FROM posts")),
        "deliveries": sorted(db.execute("SELECT post_url, release_id, state FROM deliveries")),
        "tokens": sorted(db.execute("SELECT token_hash, profile FROM tokens WHERE revoked_at IS NULL")),
        "secrets": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (data / "secrets").iterdir()},
    }, sort_keys=True))
PY
}
check() { # fichier attendu, fichier obtenu, ce qui est comparé
  python3 - "$@" <<'PY'
import json, sys
expected, found = (json.load(open(p)) for p in sys.argv[1:3])
for key, value in expected.items():
    missing = [v for v in value if v not in found[key]] if isinstance(value, list) else []
    if isinstance(value, dict):
        assert found[key] == value, f"{key} modifié"
    else:
        # La file de remise évolue toute seule : seules ses identités comptent.
        if key == "deliveries":
            known = {(d[0], d[1]) for d in found[key]}
            missing = [v for v in value if (v[0], v[1]) not in known]
        assert not missing, f"{key} : perdu {missing[:3]}"
print("ok  ", sys.argv[3])
PY
}

probe guids >"$work/guids.avant"
first="$(probe grab 1727587)"
probe state >"$work/etat.avant"
echo "ok   ancienne version ($old_commit) : recherche, NZB, remise"

bash "$repo/scripts/stack/update.sh" "$registry/ddl-bridge-fr:apres" "$stack" | tee "$work/update.log"
grep -q "$(git -C "$repo" rev-parse HEAD)" "$work/update.log"
backup="$(find "$stack" -maxdepth 1 -name 'sauvegarde-*' | sort | head -n1)"
grep -q "^digest=$registry/ddl-bridge-fr@sha256:" "$backup/image.txt"
cmp "$backup/config/profiles.yaml" "$work/profiles.historiques"
test -s "$backup/data/secrets/signing_key"
test -s "$backup/compose.yml"
probe guids >"$work/guids.apres"
cmp "$work/guids.avant" "$work/guids.apres"
probe state >"$work/etat.apres"
check "$work/etat.avant" "$work/etat.apres" "après mise à jour : GUID, NZB, remises, jetons, secrets"
probe nzb "$first" >/dev/null

# Nouveaux profils, dans un dossier dédié, puis un nouveau grab.
mkdir -p profiles
chmod 755 profiles
printf 'profiles:\n  arr:\n    max_results: 5\n    exclude_cam: true\n' >profiles/profiles.yaml
chmod 644 profiles/profiles.yaml
cp "$repo/compose.profiles.yaml" .
printf '# écrit après la mise à jour\nprofiles:\n  arr:\n    max_results: 3\n' >config/profiles.yaml
docker compose -f compose.yml -f compose.profiles.yaml up -d --no-deps ddl-bridge >/dev/null
wait_healthy
second="$(probe grab 1254207)"
probe state >"$work/etat.nouveau"
echo "ok   nouveaux profils (dossier dédié) et second NZB"
sleep 1

bash "$repo/scripts/stack/rollback.sh" "$backup" | tee "$work/rollback.log"
# L'ancienne version n'annonce pas son commit : lire le label de l'image en service.
running="$(docker inspect -f '{{.Image}}' "$(docker compose ps -q ddl-bridge)")"
[ "$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$running")" \
  = "$(git -C "$repo" rev-parse "$old_commit")" ]
grep -q "image: $registry/ddl-bridge-fr@sha256:" compose.yml
cmp config/profiles.yaml "$work/profiles.historiques"
wait_healthy
probe state >"$work/etat.retour"
check "$work/etat.nouveau" "$work/etat.retour" "après retour : tout ce qui a été créé depuis est conservé"
probe nzb "$first" >/dev/null
probe nzb "$second" >/dev/null
probe guids >"$work/guids.retour"
cmp "$work/guids.avant" "$work/guids.retour"
echo "ok   NZB d'avant et d'après la mise à jour toujours servis, mêmes GUID"

sleep 1
bash "$repo/scripts/stack/rollback.sh" "$backup" --with-database >/dev/null
wait_healthy
probe state >"$work/etat.base"
check "$work/etat.avant" "$work/etat.base" "restauration explicite de la base : état de la sauvegarde"
python3 -c 'import json,sys; a,b=(json.load(open(p)) for p in sys.argv[1:]); assert len(b["posts"]) == len(a["posts"])' \
  "$work/etat.avant" "$work/etat.base"

# De nouveau la version courante : les « -f » du conteneur sont repris, et un
# retour vers elle remet le profil dans le dossier dédié.
profiles_env() {
  local env
  env="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$(docker compose ps -q ddl-bridge)")"
  grep -qx 'PROFILES_DIR=/profiles' <<<"$env"
}
sleep 1
bash "$repo/scripts/stack/update.sh" "$registry/ddl-bridge-fr:apres" "$stack" >/dev/null
profiles_env
echo "ok   mise à jour d'une pile lancée avec deux fichiers Compose : PROFILES_DIR conservé"
# Une ancienne image qui connaît PROFILES_DIR a vu, au premier retour, le profil
# récent du dossier dédié mis de côté : le remettre pour la suite.
[ -f profiles/profiles.yaml ] || cp profiles/profiles.yaml.nouveau profiles/profiles.yaml
cp profiles/profiles.yaml "$work/profiles.dedies"
sleep 1
bash "$repo/scripts/stack/backup.sh" "$stack" >/dev/null
latest="$(find "$stack" -maxdepth 1 -name 'sauvegarde-*' | sort | tail -n1)"
printf 'profiles:\n  arr:\n    champ_d_une_version_future: 1\n' >profiles/profiles.yaml
sleep 1
bash "$repo/scripts/stack/rollback.sh" "$latest" >/dev/null
wait_healthy
profiles_env
cmp profiles/profiles.yaml "$work/profiles.dedies"
probe nzb "$first" >/dev/null  # « second » a disparu avec la base restaurée
echo "ok   retour vers une version à dossier de profils : fichier restauré au bon endroit"
echo "essai de retour arrière : OK"
