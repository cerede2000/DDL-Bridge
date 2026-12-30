"""Déroulé de la recette Stream, exécuté dans le conteneur du bridge.

Entrées par l'environnement : TOKEN, ADMINKEY, FILM_NAME, FILM_SIZE, STEP
(``first`` ou ``after-restart``). N'écrit aucun lien ni clé.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

from ddl_bridge.testing.debrid_server import content

BRIDGE, DEBRID = "http://127.0.0.1:8787", "http://debrid:8099"
NAME, SIZE = os.environ["FILM_NAME"], int(os.environ["FILM_SIZE"])
PART = 8 * 1024 * 1024
STARTS = {"début": 0, "à 80 %": SIZE * 8 // 10, "à 25 %": SIZE // 4}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def call(url: str, headers: dict | None = None, method: str = "GET"):
    request = urllib.request.Request(url, headers=headers or {}, method=method)
    try:
        with opener.open(request, timeout=120) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def get_json(url: str, headers: dict | None = None) -> dict:
    status, _, body = call(url, headers)
    expect(status == 200, f"réponse 200 ({url.split('?')[0].rsplit('/', 1)[-1]})")
    return json.loads(body)


def admin(view: str) -> dict:
    return get_json(f"{BRIDGE}/admin/api/{view}", {"X-Api-Key": os.environ["ADMINKEY"]})


def stats() -> dict:
    return get_json(f"{DEBRID}/__stats")


def expect(condition: bool, label: str) -> None:
    if not condition:
        print("ÉCHEC " + label, flush=True)
        sys.exit(1)
    if not label.startswith("réponse 200"):
        print("ok    " + label, flush=True)


def offer() -> str:
    found = get_json(f"{BRIDGE}/{os.environ['TOKEN']}/stream/movie/tt0000001.json")["streams"]
    expect(len(found) == 1 and "AllDebrid" in found[0]["name"], "un flux AllDebrid à la demande")
    url = found[0]["url"]
    expect("/play/" in url and "hoster.invalid" not in url, "adresse opaque du bridge")
    return BRIDGE + "/play/" + url.split("/play/", 1)[1]


def read(url: str, label: str, start: int) -> None:
    """Le bridge redirige sans un octet ; le lecteur lit ensuite au CDN."""
    span = {"Range": f"bytes={start}-{start + PART - 1}"}
    status, headers, body = call(url, span)
    location = headers.get("Location", "")
    expect(
        status == 302
        and body == b""
        and location.startswith(f"{DEBRID}/dl/")
        and headers.get("Cache-Control") == "no-store",
        f"{label} : redirection sans média",
    )
    status, _, body = call(location, span)
    expect(
        status == 206 and body == content(NAME, start, start + PART - 1),
        f"{label} : 8 Mio exacts lus directement au CDN",
    )


def main(step: str) -> None:
    url = offer()
    status, _, body = call(url, method="HEAD")
    if step == "first":
        expect(status == 200 and body == b"", "HEAD accepté")
        expect(stats()["unlocks"] == 0, "ni la recherche ni le HEAD ne débloquent")
    before = stats()
    for label, start in STARTS.items():
        read(url, label, start)
    after = stats()
    expect(after["unlocks"] - before["unlocks"] == 1, "un seul déblocage pour toute la lecture")
    # Le CDN n'a servi que les lectures du lecteur et la sonde d'un octet.
    extra = after["served"] - before["served"] - PART * len(STARTS)
    expect(0 <= extra <= 1024, "le bridge n'a lu aucun contenu du fichier")
    view = admin("stream")
    expect("cache" not in view and view["plays"]["recent"], "diagnostic sans cache")
    obsolete = admin("dashboard")
    expect("MEDIAFLOW_URL" in json.dumps(obsolete), "anciens réglages signalés dans la console")


main(os.environ["STEP"])
