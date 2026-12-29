"""Déroulé de la recette Stream, exécuté dans le conteneur du bridge.

Entrées par l'environnement : TOKEN, ADMINKEY, FILM_NAME, FILM_SIZE, STEP
(``first`` ou ``after-restart``). N'écrit aucun lien ni clé.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

from ddl_bridge.testing.debrid_server import content

BRIDGE, DEBRID = "http://127.0.0.1:8787", "http://debrid:8099"
NAME, SIZE = os.environ["FILM_NAME"], int(os.environ["FILM_SIZE"])
PART = 8 * 1024 * 1024
STARTS = {"début": 0, "à 80 %": SIZE * 8 // 10, "à 25 %": SIZE // 4}


def call(url: str, headers: dict | None = None, method: str = "GET"):
    request = urllib.request.Request(url, headers=headers or {}, method=method)
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.status, response.headers, response.read()


def get_json(url: str, headers: dict | None = None) -> dict:
    return json.loads(call(url, headers)[2])


def cache() -> dict:
    view = get_json(f"{BRIDGE}/admin/api/stream", {"X-Api-Key": os.environ["ADMINKEY"]})
    return view["cache"]


def unlocks() -> int:
    return get_json(f"{DEBRID}/__stats")["unlocks"]


def expect(condition: bool, label: str) -> None:
    print(("ok    " if condition else "ÉCHEC ") + label, flush=True)
    if not condition:
        sys.exit(1)


def offer() -> str:
    found = get_json(f"{BRIDGE}/{os.environ['TOKEN']}/stream/movie/tt0000001.json")["streams"]
    expect(len(found) == 1 and "AllDebrid" in found[0]["name"], "un flux AllDebrid à la demande")
    url = found[0]["url"]
    expect("/play/" in url and "hoster.invalid" not in url, "adresse opaque du bridge")
    return BRIDGE + "/play/" + url.split("/play/", 1)[1]


def read(url: str, label: str, start: int) -> int:
    """Octets servis par le cache pendant cette lecture."""
    before = cache()["cache_bytes"]
    began = time.monotonic()
    status, headers, body = call(url, {"Range": f"bytes={start}-{start + PART - 1}"})
    took = time.monotonic() - began
    expect(
        status == 206
        and headers["Content-Range"] == f"bytes {start}-{start + PART - 1}/{SIZE}"
        and headers.get("X-DDL-Stream-Cache") == "on"
        and body == content(NAME, start, start + PART - 1),
        f"{label} : 8 Mio exacts en {took:.2f} s",
    )
    return cache()["cache_bytes"] - before


def main(step: str) -> None:
    url = offer()
    if step == "first":
        status, headers, _ = call(url, method="HEAD")
        expect(status == 200 and headers["Accept-Ranges"] == "bytes", "HEAD accepté")
        expect(unlocks() == 0, "ni la recherche ni le HEAD ne débloquent")
        for label, start in STARTS.items():
            read(url, label, start)
        expect(read(url, "à 80 % (bis)", STARTS["à 80 %"]) >= PART, "relu depuis le cache")
        expect(unlocks() == 1, "un seul déblocage pour toute la lecture")
        status, headers, body = call(url, {"Range": "bytes=-1000"})
        expect(body == content(NAME, SIZE - 1000, SIZE - 1), "les 1000 derniers octets")
    else:
        expect(read(url, "après redémarrage, à 80 %", STARTS["à 80 %"]) >= PART, "cache conservé")


main(os.environ["STEP"])
