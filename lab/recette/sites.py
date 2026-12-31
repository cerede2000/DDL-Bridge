"""Cinq faux sites : 33 éditions fictives de « Stick » S01, 41 occurrences.

Aucun média, aucun vrai lien : la destination est chez « hoster.invalid ».
Chaque requête reçue est écrite sur la sortie avec l'agent du client, pour
prouver que le navigateur a bien demandé la page.

Sert aussi de module à ``tests/test_recette.py``.
"""

from __future__ import annotations

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

SITES = ("s1", "s2", "s3", "s4", "s5")
HOSTER = "hoster.invalid"
TEST_SITEKEY = "1x00000000000000000000AA"  # clé Cloudflare « toujours réussie »
TEST_TOKEN = "XXXX.DUMMY.TOKEN.XXXX"
REAL_SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js"

# Les éditions présentes sur plusieurs sites : miroirs du même épisode.
MIRRORS = [
    (1, "s1", "gone"),  # 302 puis 404
    (1, "s2", "js"),
    (1, "s3", "late"),  # miroir valide, mais lent
    (1, "s4", "protected"),
    (2, "s1", "protected"),
    (2, "s3", "js"),
    (3, "s2", "gone"),  # aucun miroir utilisable
    (3, "s4", "protected"),
    (3, "s5", "empty"),
    (4, "s2", "js"),  # deux réussites
    (4, "s5", "js"),
    (5, "s3", "direct"),
    (5, "s4", "turnstile"),
]
ALONE = {6: "turnstile", 7: "direct", 8: "empty", 9: "drift", 10: "gone", 11: "protected"}


def occurrences() -> list[tuple[int, str, str]]:
    singles = [(n, SITES[n % 5], ALONE.get(n, "js")) for n in range(6, 34)]
    return MIRRORS + singles


def ref(episode: int) -> str:
    return f"stick-s01e{episode:02d}"


def name(episode: int) -> str:
    return f"Stick.S01E{episode:02d}.FRENCH.1080p.WEB-DL.x264-REC"


def size(episode: int) -> int:
    return 700_000_000 + episode * 1_000_000


def destination(episode: int) -> str:
    return f"https://{HOSTER}/recette/{name(episode)}.mkv"


def catalogue(site: str, base: str) -> dict:
    return {
        "releases": [
            {
                "ref": ref(episode),
                "name": name(episode),
                "title": "Stick",
                "season": 1,
                "episode": episode,
                "size": size(episode),
                "revision": 1,
                "page": f"{base}/{site}/p/{ref(episode)}",
            }
            for episode, where, _ in occurrences()
            if where == site
        ]
    }


def document(body: str) -> bytes:
    return (
        '<!doctype html><html lang="fr"><head><meta charset="utf-8">'
        f"<title>Recette</title></head><body>{body}</body></html>"
    ).encode()


def page(episode: int, behaviour: str, script: str) -> bytes:
    shell = f'<div id="recette-shell" data-edition="{ref(episode)}"></div>'
    if behaviour == "direct":
        return document(f'{shell}<a id="destination" href="{destination(episode)}">lien</a>')
    if behaviour == "protected":  # un défi que rien ne doit passer
        return document(f'{shell}<div class="g-recaptcha" data-sitekey="6LcRecetteFictive"></div>')
    revision = 2 if behaviour == "drift" else 1
    parts = json.dumps(["https:/", HOSTER, "recette", f"{name(episode)}.mkv"])
    empty = "true" if behaviour == "empty" else "false"
    reveal = f"""
<div id="recette-contenu"></div>
<script>
window.reveler = function (jeton) {{
  var bloc = document.createElement("div");
  bloc.setAttribute("data-rendered", ["rendu", "js"].join("-"));
  bloc.setAttribute("data-edition", "{ref(episode)}");
  bloc.setAttribute("data-revision", "{revision}");
  bloc.setAttribute("data-season", "1");
  bloc.setAttribute("data-episode", "{episode}");
  bloc.setAttribute("data-type", "episode");
  if (jeton) bloc.setAttribute("data-turnstile", jeton);
  if ({empty}) {{
    var grille = document.createElement("table");
    grille.id = "liens";
    bloc.appendChild(grille);
  }} else {{
    var lien = document.createElement("a");
    lien.id = "destination";
    lien.href = {parts}.join("/");
    lien.textContent = "destination";
    bloc.appendChild(lien);
  }}
  document.getElementById("recette-contenu").appendChild(bloc);
}};
</script>"""
    if behaviour == "turnstile":
        widget = (
            f'<div class="cf-turnstile" data-sitekey="{TEST_SITEKEY}" data-callback="reveler">'
            f'</div><script src="{script}" async defer></script>'
        )
        return document(shell + reveal + widget)
    return document(shell + reveal + "<script>window.reveler();</script>")


def rendered(episode: int, behaviour: str) -> str:
    """Ce que le script de la page écrirait : sert aux doubles du solver."""
    revision = 2 if behaviour == "drift" else 1
    token = f' data-turnstile="{TEST_TOKEN}"' if behaviour == "turnstile" else ""
    inside = (
        '<table id="liens"></table>'
        if behaviour == "empty"
        else f'<a id="destination" href="{destination(episode)}">lien</a>'
    )
    return (
        f'<div data-rendered="rendu-js" data-edition="{ref(episode)}" '
        f'data-revision="{revision}" data-season="1" data-episode="{episode}" '
        f'data-type="episode"{token}>{inside}</div>'
    )


# Remplace le script de Cloudflare quand le réseau d'essai est coupé d'Internet :
# le verdict est alors SIMULÉ.
STUB = f"""
window.setTimeout(function () {{
  document.querySelectorAll(".cf-turnstile").forEach(function (widget) {{
    window[widget.getAttribute("data-callback")]("{TEST_TOKEN}");
  }});
}}, 500);
""".encode()


class Handler(BaseHTTPRequestHandler):
    script = "/turnstile-stub.js"
    hits: ClassVar[list[tuple[str, str]]] = []
    changed: ClassVar[dict[tuple[str, int], str]] = {}  # essais : un site qui change
    echo = True

    def log_message(self, *args):
        pass

    def send(self, status: int, body: bytes, kind="text/html; charset=utf-8", **headers):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        agent = self.headers.get("User-Agent", "")
        browser = "navigateur" if "Chrome" in agent else "client"
        self.hits.append((browser, path))
        if self.echo:
            print(f"demande {browser} {path}", flush=True)
        if path == "/turnstile-stub.js":
            return self.send(200, STUB, "application/javascript")
        parts = path.strip("/").split("/")
        site = parts[0] if parts else ""
        if site in SITES and parts[1:] == ["catalogue.json"]:
            host = self.headers.get("Host", "")
            body = json.dumps(catalogue(site, f"http://{host}")).encode()
            return self.send(200, body, "application/json")
        if site in SITES and len(parts) == 3 and parts[1] == "p":
            for episode, where, behaviour in occurrences():
                if where == site and ref(episode) == parts[2]:
                    behaviour = self.changed.get((site, episode), behaviour)
                    if behaviour == "quota":
                        return self.send(429, document("patientez"), Retry_After="120")
                    if behaviour == "gone":
                        return self.send(302, b"", Location=f"/{site}/absent")
                    if behaviour == "late":
                        time.sleep(3)
                    return self.send(200, page(episode, behaviour, self.script))
        return self.send(404, document("absent"))


def serve(address: str = "0.0.0.0", port: int = 8000) -> ThreadingHTTPServer:
    Handler.script = os.environ.get("TURNSTILE_SCRIPT", "/turnstile-stub.js")
    return ThreadingHTTPServer((address, port), Handler)


if __name__ == "__main__":
    print("faux sites prêts", file=sys.stderr, flush=True)
    serve().serve_forever()
