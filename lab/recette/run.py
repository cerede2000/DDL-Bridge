"""Déroulé de la recette, exécuté dans le conteneur du bridge.

Entrées par l'environnement : APIKEY, ADMINKEY, STEP (``search``, ``deliver`` ou
``after-restart``). N'écrit aucun lien ni clé.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from xml.etree import ElementTree as ET

BRIDGE, RDT = "http://127.0.0.1:8787", "http://rdt:6500"
# L'édition 6, derrière un widget Turnstile, reste une vérification humaine.
USABLE = {1, 2, 4, 5, 7, *range(12, 34)}


def get(url: str, data: bytes | None = None, headers: dict | None = None) -> bytes:
    request = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def renderer() -> dict:
    board = get(f"{BRIDGE}/admin/api/dashboard", headers={"X-Api-Key": os.environ["ADMINKEY"]})
    return json.loads(board)["renderer"]


def search() -> dict[int, str]:
    query = urllib.parse.urlencode(
        {
            "t": "tvsearch",
            "q": "Stick",
            "season": "1",
            "limit": "100",
            "apikey": os.environ["APIKEY"],
        }
    )
    channel = ET.fromstring(get(f"{BRIDGE}/api?{query}")).find("channel")
    return {
        int(item.findtext("title").split("S01E")[1][:2]): item.find("enclosure").get("url")
        for item in channel.findall("item")
    }


def grab(url: str) -> None:
    nzb = get(url.replace("http://ddl-bridge:8787", BRIDGE))
    get(f"{RDT}/_add?category=sonarr", data=nzb)


def rdt() -> dict:
    return json.loads(get(f"{RDT}/_state"))


def capabilities() -> dict:
    view = get(f"{BRIDGE}/admin/api/rdt", headers={"X-Api-Key": os.environ["ADMINKEY"]})
    return json.loads(view)["capabilities"]


def discovered(mode: str) -> None:
    deadline = time.monotonic() + 60
    while (found := capabilities()).get("mode") != mode and time.monotonic() < deadline:
        time.sleep(1)
    expect(
        (found.get("mode"), found.get("debrid"), found["policy"]["origin"])
        == (mode, "alldebrid", "rdt"),
        f"débrideur découvert, mode {mode}, hébergeurs venus de RDT",
    )


def expect(condition: bool, label: str) -> None:
    print(("ok    " if condition else "ÉCHEC ") + label, flush=True)
    if not condition:
        sys.exit(1)


def main(step: str) -> None:
    if step == "compatible":
        discovered("compatible")
    elif step == "native":
        get(f"{RDT}/_native", data=b"")
    elif step == "after-native":
        discovered("native")
        expect(set(search()) == USABLE, "même sélection avec l'endpoint natif")
    elif step == "search":
        before = renderer()["rendered"]
        found = search()
        after = renderer()["rendered"]
        expect(set(found) == USABLE, f"{len(found)} éditions proposées sur 33, les 27 attendues")
        expect(after - before >= 27, f"rendus : {before} avant, {after} après")
    elif step == "deliver":
        get(f"{RDT}/_drop", data=b"")  # la première réponse de RDT sera perdue
        links = search()
        grab(links[1])
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not rdt()["posts"]:
            time.sleep(1)
        expect(len(rdt()["posts"]) == 1, "un envoi DdlLinks, réponse perdue")
        grab(links[1])  # second clic
        time.sleep(8)
        state = rdt()
        expect(len(state["posts"]) == 1, "second clic : aucun nouvel envoi")
        expect(len(state["items"]) == 1, "une seule tâche")
    else:
        time.sleep(10)
        state = rdt()
        expect(len(state["posts"]) == 1, "après redémarrage : aucun nouvel envoi")
        (item,) = state["items"]
        expect(item["category"] == "sonarr", "catégorie sonarr")
        links = state["posts"][0]["links"].split("\n")
        expect(
            len(links) == 1 and links[0].endswith("Stick.S01E01.FRENCH.1080p.WEB-DL.x264-REC.mkv"),
            "un seul lien, celui de l'édition S01E01",
        )
        expect(len(item["downloads"]) == 1, "une seule entrée de téléchargement")


main(os.environ["STEP"])
