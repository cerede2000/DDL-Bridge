#!/usr/bin/env python3
"""Choisir une version d'un contenu, l'ouvrir dans VLC, mesurer la lecture.

L'adresse du manifest Stremio (elle contient le jeton) est lue dans le trousseau
macOS, service « DDL-Bridge-4K », compte « manifest » ; elle n'est jamais
affichée. Si le compte « admin » existe dans le même service (ou
DDL_BRIDGE_ADMIN_KEY), les compteurs du bridge sont relevés avec la mesure.
Aucune adresse privée n'est affichée : seulement les hôtes contactés.

    ./DDL-Bridge-4K-Test.command [identifiant]     # tt0000000 ou tt0000000:1:2

N'utiliser que des contenus que vous avez le droit de lire. Ce programme ne
modifie rien sur le Mac, hormis le lancement de VLC quand vous le demandez.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

SERVICE = "DDL-Bridge-4K"
PART = 8 * 1024 * 1024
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


def request(url: str, headers: dict | None = None, method: str = "GET", limit: int | None = None):
    """(statut, en-têtes, corps, premier octet, durée, redirections). Aucune
    exception ne porte l'adresse."""
    hosts = Hosts()
    opener = urllib.request.build_opener(hosts)
    asked = urllib.request.Request(url, headers=headers or {}, method=method)
    started = time.monotonic()
    try:
        with opener.open(asked, timeout=60) as response:
            body = bytearray()
            first = None
            while method != "HEAD":
                chunk = response.read(256 * 1024)
                if first is None:
                    first = time.monotonic() - started
                if not chunk:
                    break
                body += chunk
                if limit is not None and len(body) >= limit:
                    break
            took = time.monotonic() - started
            return response.status, response.headers, bytes(body), first, took, hosts.seen
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, b"", None, time.monotonic() - started, hosts.seen
    except Exception as exc:  # réseau : le type suffit, pas le message
        raise SystemExit(f"Échec réseau ({type(exc).__name__}). Le bridge répond-il ?") from None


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


def admin_counters(base: str) -> dict | None:
    key = os.environ.get("DDL_BRIDGE_ADMIN_KEY") or keychain("admin")
    if not key:
        return None
    parts = urlsplit(base)
    origin = f"{parts.scheme}://{parts.netloc}"
    status, _, body, *_ = request(f"{origin}/admin/api/stream", {"X-Api-Key": key})
    if status != 200:
        print(f"Compteurs indisponibles (HTTP {status}).")
        return None
    cache = json.loads(body).get("cache", {})
    return cache if cache.get("enabled") else None


def streams(base: str, ident: str) -> list[dict]:
    kind = "series" if ":" in ident else "movie"
    status, _, body, *_ = request(f"{base}/stream/{kind}/{ident}.json")
    if status != 200:
        raise SystemExit(f"Recherche refusée (HTTP {status}) : jeton ou adresse à vérifier.")
    return json.loads(body).get("streams", [])


def describe(number: int, stream: dict) -> str:
    lines = stream.get("description", "").split("\n")
    name = stream.get("name", "").replace("\n", " ")
    how = "AllDebrid à la demande" if "AllDebrid" in name else "direct"
    return f"{number:>2}. {name}  [{how}]\n      " + "\n      ".join(lines[:3])


def is_4k(stream: dict) -> bool:
    return "2160" in stream.get("name", "") + stream.get("description", "")


def measure(url: str, base: str) -> None:
    status, headers, _, _, _, hops = request(url, {"Range": "bytes=0-0"}, limit=1)
    total = (headers.get("Content-Range") or "").rsplit("/", 1)[-1]
    print(f"Sonde : HTTP {status}, taille {total or 'inconnue'}, cache "
          f"{headers.get('X-DDL-Stream-Cache', 'sans')}")
    for hop in hops:
        print(f"  redirection {hop}")
    if status != 206 or not total.isdigit():
        error = headers.get("X-DDL-Stream-Error")
        raise SystemExit(f"Lecture par plages impossible{f' ({error})' if error else ''}.")
    size = int(total)
    length = min(PART, size)
    at = lambda share: min(int(size * share), size - length)  # noqa: E731
    seen: dict[int, str] = {}
    print("\nLecture            HTTP  Content-Range                 octets  1er octet   durée   Mbit/s")
    for label, start in (("début", 0), ("à 80 %", at(0.8)), ("à 25 %", at(0.25)),
                         ("à 80 % (bis)", at(0.8))):
        before = admin_counters(base)
        end = start + length - 1
        status, headers, body, first, took, _ = request(url, {"Range": f"bytes={start}-{end}"})
        after = admin_counters(base)
        digest = hashlib.sha256(body).hexdigest()
        rate = len(body) * 8 / took / 1e6 if took else 0
        print(f"{label:<17}  {status:<4}  {headers.get('Content-Range', '—'):<28}  "
              f"{len(body):>7}  {first or 0:>8.2f}s  {took:>5.2f}s  {rate:>7.1f}")
        if len(body) != length:
            print("  ! nombre d'octets inattendu")
        if seen.get(start) not in (None, digest):
            print("  ! les octets diffèrent d'une lecture à l'autre")
        seen[start] = digest
        if before and after:
            cached = after["cache_bytes"] - before["cache_bytes"]
            upstream = after["upstream_bytes"] - before["upstream_bytes"]
            print(f"  bridge : {cached} octets du cache, {upstream} lus en amont "
                  "(lecture d'avance comprise)")


def main(argv: list[str]) -> None:
    base = manifest_base()
    ident = (argv[1] if len(argv) > 1 else input("Identifiant (tt… ou tt…:saison:épisode) : ")).strip()
    if not CONTENT_ID.fullmatch(ident):
        raise SystemExit("Identifiant non reconnu.")
    found = streams(base, ident)
    shown = [s for s in found if is_4k(s)]
    if not shown:
        print(f"Aucune version 4K ; {len(found)} version(s) au total.")
        shown = found
    if not shown:
        raise SystemExit(
            "Aucun flux. La console /admin indique pourquoi (page Stream, et Validations "
            "pour une vérification humaine demandée par une source)."
        )
    print()
    for number, stream in enumerate(shown, 1):
        print(describe(number, stream))
    choice = input("\nNuméro (Entrée pour quitter) : ").strip()
    if not choice.isdigit() or not 1 <= int(choice) <= len(shown):
        return
    url = shown[int(choice) - 1]["url"]
    if urlsplit(url).scheme not in ("http", "https"):
        raise SystemExit("Lien proposé non pris en charge.")
    print(f"Hôte du lien proposé : {urlsplit(url).netloc}")
    action = input("o : ouvrir dans VLC · m : mesurer la lecture · Entrée : quitter : ").strip()
    if action == "m":
        measure(url, base)
    elif action == "o":
        subprocess.run(["open", "-a", "VLC", url], check=False)
        print("VLC lancé.")


if __name__ == "__main__":
    main(sys.argv)
