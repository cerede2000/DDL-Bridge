#!/usr/bin/env python3
"""Vérifier, depuis le poste du lecteur, ce qu'un manifeste Stremio remet.

Marche avec le manifeste privé de DDL Bridge comme avec celui d'AIOStreams : on
voit ainsi ce qui sort du bridge, puis ce qui reste après AIOStreams. Pour le
fichier choisi, un seul octet est demandé, avec les en-têtes annoncés, et les
hôtes traversés sont affichés. Le bridge ne doit jamais être celui qui répond
avec le fichier.

L'adresse du manifeste (elle contient un jeton) est lue dans le trousseau macOS,
service « DDL-Bridge », compte « manifest », ou dans DDL_BRIDGE_MANIFEST. Elle
n'est jamais affichée, ni aucune adresse ni valeur d'en-tête.

    ./DDL-Bridge-Remise.command [identifiant]     # tt0000000 ou tt0000000:1:2

N'utiliser que des contenus que vous avez le droit de lire. Ce programme ne
modifie rien, hormis le lancement de VLC quand vous le demandez. Il ne crée
aucune tâche dans RDT Client.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

SERVICE = "DDL-Bridge"
CONTENT_ID = re.compile(r"tt\d{5,10}(:\d{1,3}:\d{1,4})?")


def keychain(account: str) -> str:
    try:
        found = subprocess.run(
            ["security", "find-generic-password", "-s", SERVICE, "-a", account, "-w"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return found.stdout.strip() if found.returncode == 0 else ""


class Hosts(urllib.request.HTTPRedirectHandler):
    """Retient les hôtes traversés, jamais les chemins."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.seen.append(f"{code} → {urlsplit(newurl).netloc}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url: str, headers: dict | None = None, limit: int | None = None):
    """(statut, en-têtes, corps, adresse finale, redirections). Aucune exception
    ne porte l'adresse."""
    hosts = Hosts()
    opener = urllib.request.build_opener(hosts)
    try:
        with opener.open(urllib.request.Request(url, headers=headers or {}), timeout=60) as r:
            body = r.read(limit) if limit else r.read()
            return r.status, r.headers, body, r.url, hosts.seen
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, b"", url, hosts.seen
    except Exception as exc:  # réseau : le type suffit, pas le message
        raise SystemExit(f"Échec réseau ({type(exc).__name__}).") from None


def manifest_base() -> str:
    url = os.environ.get("DDL_BRIDGE_MANIFEST") or keychain("manifest")
    if not url:
        raise SystemExit(
            f"Manifest introuvable dans le trousseau (service « {SERVICE} », compte "
            "« manifest »).\nPour l'y ajouter sans l'afficher :\n"
            f"  security add-generic-password -s {SERVICE} -a manifest -w"
        )
    url = url.strip()
    if urlsplit(url).scheme not in ("http", "https"):
        raise SystemExit("L'adresse enregistrée n'est pas une adresse HTTP.")
    return url.removesuffix("/manifest.json")


def streams(base: str, ident: str) -> list[dict]:
    kind = "series" if ":" in ident else "movie"
    status, _, body, *_ = request(f"{base}/stream/{kind}/{ident}.json")
    if status != 200:
        raise SystemExit(f"Recherche refusée (HTTP {status}) : jeton ou adresse à vérifier.")
    return json.loads(body).get("streams", [])


def request_headers(stream: dict) -> dict[str, str]:
    hints = stream.get("behaviorHints") or {}
    return dict((hints.get("proxyHeaders") or {}).get("request") or {})


def describe(number: int, stream: dict) -> str:
    lines = stream.get("description", "").split("\n")
    name = stream.get("name", "").replace("\n", " ")
    path = urlsplit(stream.get("url") or "").path
    how = "débloqué à l'ouverture" if path.startswith("/play/") else "adresse directe"
    if names := sorted(request_headers(stream)):
        how += f", en-têtes {', '.join(names)}"
    return f"{number:>2}. {name}  [{how}]\n      " + "\n      ".join(lines[:3])


def check(stream: dict) -> None:
    url, headers = stream["url"], request_headers(stream)
    status, answer, body, final, hops = request(url, {**headers, "Range": "bytes=0-0"}, limit=1)
    total = (answer.get("Content-Range") or "").rsplit("/", 1)[-1]
    print(f"Sonde : HTTP {status}, type {answer.get('Content-Type', 'inconnu')}, "
          f"taille {total if total.isdigit() else 'inconnue'}")
    for hop in hops:
        print(f"  redirection {hop}")
    print(f"  fichier servi par {urlsplit(final).netloc}")
    if urlsplit(final).path.startswith("/play/") and body:
        print("  ! le bridge a répondu avec un contenu : ce n'est pas attendu")
    if error := answer.get("X-DDL-Stream-Error"):
        print(f"  refus du bridge : {error}")
    if status not in (200, 206):
        raise SystemExit("La source n'a pas répondu comme un fichier lisible.")


def open_in_vlc(stream: dict) -> None:
    options = []
    for name, value in request_headers(stream).items():
        option = {"user-agent": "--http-user-agent", "referer": "--http-referrer"}.get(name.lower())
        if option is None:
            raise SystemExit(f"VLC ne sait pas envoyer l'en-tête {name} : essayer un autre lecteur.")
        options.append(f"{option}={value}")
    command = ["open", "-na", "VLC", "--args", *options, stream["url"]]
    subprocess.run(command, check=False)
    print("VLC lancé.")


def main(argv: list[str]) -> None:
    base = manifest_base()
    ident = (argv[1] if len(argv) > 1 else input("Identifiant (tt… ou tt…:saison:épisode) : ")).strip()
    if not CONTENT_ID.fullmatch(ident):
        raise SystemExit("Identifiant non reconnu.")
    found = streams(base, ident)
    if not found:
        raise SystemExit(
            "Aucun flux. La console /admin du bridge indique pourquoi (page Stream, et "
            "Validations pour une vérification humaine demandée par une source)."
        )
    print()
    for number, stream in enumerate(found, 1):
        print(describe(number, stream))
    choice = input("\nNuméro (Entrée pour quitter) : ").strip()
    if not choice.isdigit() or not 1 <= int(choice) <= len(found):
        return
    stream = found[int(choice) - 1]
    if urlsplit(stream.get("url") or "").scheme not in ("http", "https"):
        raise SystemExit("Lien proposé non pris en charge.")
    print(f"Hôte du lien proposé : {urlsplit(stream['url']).netloc}")
    action = input("v : vérifier · o : ouvrir dans VLC · Entrée : quitter : ").strip()
    if action == "v":
        check(stream)
    elif action == "o":
        open_in_vlc(stream)


if __name__ == "__main__":
    main(sys.argv)
