#!/usr/bin/env bash
# Les images du bridge et du navigateur dans une pile jetable : bac à sable,
# isolation réseau et, avec E2E=1 (accès à Internet requis), une page réelle
# à travers le proxy.
#   DDL_BRIDGE_IMAGE=… DDL_MANUAL_BROWSER_IMAGE=… [E2E=1] lab/manual_browser_test.sh
set -euo pipefail
cd "$(dirname "$0")/.."
: "${DDL_BRIDGE_IMAGE:?}" "${DDL_MANUAL_BROWSER_IMAGE:?}"
export DDL_BRIDGE_IMAGE DDL_MANUAL_BROWSER_IMAGE
work="$(mktemp -d)"
export MANUAL_BROWSER_KEY_PATH="$work/manual_browser_key"
export MANUAL_EGRESS_KEY_PATH="$work/manual_egress_key"
export BRIDGE_HOST_PORT="${BRIDGE_HOST_PORT:-18797}" CONFIG_PATH="${CONFIG_PATH:-./config}"
compose=(docker compose -p ddl-browser-test -f compose.yaml -f compose.manual-browser.yaml)
cleanup() {
  "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf -- "$work"
}
trap cleanup EXIT
for key in "$MANUAL_BROWSER_KEY_PATH" "$MANUAL_EGRESS_KEY_PATH"; do
  head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' >"$key"
  # Lisible par l'utilisateur des conteneurs sans changer de propriétaire ;
  # le dossier, lui, reste privé.
  chmod 0444 "$key"
done

"${compose[@]}" up -d --no-build --wait --wait-timeout 180 ddl-bridge manual-egress manual-browser
python=/app/.venv/bin/python

# 1. Chromium avec son bac à sable, sans Internet.
"${compose[@]}" run --rm --no-deps -v "$PWD/lab/manual_browser_smoke.py:/smoke.py:ro" \
  --entrypoint "$python" manual-browser /smoke.py

# 2. Le navigateur n'a ni Internet, ni DNS public, ni la clé qui ouvre le proxy.
"${compose[@]}" exec -T manual-browser "$python" - <<'PY'
import os, socket

def reachable(host, port):
    try:
        socket.create_connection((host, port), 3).close()
        return True
    except OSError:
        return False

assert not reachable("1.1.1.1", 443), "sortie directe"
assert not reachable("example.com", 443), "sortie directe par nom"
assert not os.path.exists("/run/secrets/manual_egress_key"), "clé de signature présente"
assert reachable("manual-egress", 3129)

def proxy(request):
    with socket.create_connection(("manual-egress", 3129), 5) as sock:
        sock.sendall(request.encode())
        return sock.recv(64).split(b" ")[1]

assert proxy("CONNECT example.com:443 HTTP/1.1\r\n\r\n") == b"407"
assert proxy("GET http://example.com/ HTTP/1.1\r\n\r\n") == b"403"
forged = "Basic YTpiLmM="
assert proxy(f"CONNECT example.com:443 HTTP/1.1\r\nProxy-Authorization: {forged}\r\n\r\n") == b"403"
print("PASS navigateur isolé, proxy fermé sans laissez-passer")
PY

# 3. Le bridge pilote le navigateur ; le proxy refuse les adresses privées.
"${compose[@]}" exec -T -e E2E="${E2E:-}" ddl-bridge "$python" - <<'PY'
import base64, os, socket, time, uuid
import httpx
from ddl_bridge.manual_browser.protocol import Start, grant

key = lambda name: open(f"/run/secrets/{name}").read().strip()
api = httpx.Client(
    base_url="http://manual-browser:8790",
    headers={"Authorization": "Bearer " + key("manual_browser_key")},
    timeout=60,
    trust_env=False,
)
assert api.get("/health").json()["status"] == "ready"
assert httpx.get("http://manual-browser:8790/health", trust_env=False).status_code == 401
try:
    socket.create_connection(("manual-egress", 3129), 3)
    raise AssertionError("le bridge atteint le proxy de sortie")
except OSError:
    pass

def session(host):
    spec = Start(id=uuid.uuid4().hex, url=f"https://{host}/", hosts=(host,),
                 expires_at=time.time() + 300)
    spec.grant = grant(key("manual_egress_key"), spec)
    return spec, api.post("/sessions", json=spec.model_dump(mode="json"))

# Un nom public qui désigne une adresse privée ne passe pas.
spec, response = session("localtest.me")
assert response.status_code == 503, response.text
if os.environ.get("E2E"):
    spec, response = session("example.com")
    assert response.status_code == 200, response.text
    frame = api.get(f"/sessions/{spec.id}/frame")
    assert frame.status_code == 200 and frame.content.startswith(b"\xff\xd8")
    assert len(frame.content) > 5000
    assert api.delete(f"/sessions/{spec.id}").status_code == 200
    assert api.get(f"/sessions/{spec.id}/frame").status_code == 404
    print("PASS page réelle à travers le proxy, fermeture de session")
assert api.get("/health").json() == {"status": "ready", "active": 0}
print("PASS pilotage par le bridge, adresse privée refusée")
PY

# 4. Aucun port publié pour le navigateur ni son proxy, aucun secret journalisé.
for service in manual-browser manual-egress; do
  [ -z "$("${compose[@]}" ps --format '{{range .Publishers}}{{if .PublishedPort}}{{.PublishedPort}}{{end}}{{end}}' "$service")" ]
done
logs="$("${compose[@]}" logs)"
if grep -qF "$(cat "$MANUAL_BROWSER_KEY_PATH")" <<<"$logs"; then echo "secret journalisé" >&2; exit 1; fi
if grep -qF "$(cat "$MANUAL_EGRESS_KEY_PATH")" <<<"$logs"; then echo "secret journalisé" >&2; exit 1; fi
echo "navigateur : OK"
