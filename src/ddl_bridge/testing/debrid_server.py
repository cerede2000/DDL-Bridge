"""Faux AllDebrid et son CDN, pour les tests et les recettes du Stream.

API (``/v4/…``, dont la préqualification : ``link/redirector`` et
``link/infos``) et fichiers (``/dl/<jeton>/<nom>``) sur le même serveur. Les
fichiers peuvent peser des gigaoctets : leur contenu est calculé à la demande,
chaque bloc de 64 Kio dépendant du nom et de sa position, sans mémoire. Le
bridge n'a aucun code commun avec ce double, en particulier pour les plages.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote

BLOCK = 64 * 1024
KEY = "cle-stream-de-recette"


def content(name: str, start: int, end: int) -> bytes:
    """Octets ``[start, end]`` du fichier ``name``."""
    parts = []
    for index in range(start // BLOCK, end // BLOCK + 1):
        seed = hashlib.sha256(f"{name}:{index}".encode()).digest()
        parts.append((seed * (BLOCK // len(seed)))[:BLOCK])
    first = start - start // BLOCK * BLOCK
    return b"".join(parts)[first : first + end - start + 1]


@dataclass
class File:
    name: str = "Film.2020.FRENCH.1080p.WEB.x264-GRP.mkv"
    size: int = 8 * 1024 * 1024
    delayed: int = 0  # questions avant que le fichier soit prêt
    error: str = ""  # code AllDebrid rendu à la place
    ranges: bool = True
    content_type: str = "video/x-matroska"
    generation: int = 0  # change le contenu et les adresses : autre fichier


@dataclass
class State:
    files: dict[str, File] = field(default_factory=dict)  # lien d'hébergeur → fichier
    hosts: dict = field(
        default_factory=lambda: {
            name: {"domains": [domain], "status": True}
            for name, domain in (
                ("rapidgator", "rapidgator.net"),
                ("1fichier", "1fichier.com"),
                ("turbobit", "turbobit.net"),
                ("recette", "hoster.invalid"),
            )
        }
    )
    # Page intermédiaire → liens d'hébergeur qu'elle cache, ou code d'erreur.
    pages: dict = field(default_factory=dict)
    virtual: dict = field(default_factory=dict)  # lien virtuel → lien d'hébergeur
    throttle: int = 0  # non nul : préqualification refusée, Retry-After en secondes
    premium: bool = True
    quotas: dict = field(default_factory=dict)
    expired: set = field(default_factory=set)  # jetons d'adresse périmés
    calls: list = field(default_factory=list)  # (méthode, chemin, Range)
    served: int = 0  # octets de fichiers réellement envoyés
    generation: dict = field(default_factory=dict)  # lien → adresses émises
    delays: dict = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def token(self, link: str) -> str:
        number = self.generation.get(link, 0)
        return f"{hashlib.sha256(link.encode()).hexdigest()[:12]}-{number}"

    def expire(self, link: str) -> None:
        """L'adresse émise cesse de valoir ; la suivante sera différente."""
        with self.lock:
            self.expired.add(self.token(link))
            self.generation[link] = self.generation.get(link, 0) + 1


def parse_range(value: str, size: int) -> tuple[int, int] | str | None:
    """(début, fin), None sans plage utilisable, "416" hors du fichier."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", value.strip())
    if not match or not any(match.groups()):
        return None
    first, last = match.groups()
    if not first:
        length = int(last)
        return (max(0, size - length), size - 1) if length else "416"
    start = int(first)
    if start >= size:
        return "416"
    end = min(int(last), size - 1) if last else size - 1
    return (start, end) if end >= start else None


def handler(state: State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "ddl-bridge-fakedebrid"

        def log_message(self, fmt, *args):
            pass

        def _send(self, status, body=b"", content_type="application/json", headers=()):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in headers:
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, payload, status=200):
            self._send(status, json.dumps(payload).encode())

        def _ok(self, data):
            self._json({"status": "success", "data": data})

        def _error(self, code):
            self._json({"status": "error", "error": {"code": code, "message": "recette"}})

        def _authorized(self) -> bool:
            sent = self.headers.get("Authorization", "")
            if not sent:
                self._error("AUTH_MISSING_APIKEY")
            elif sent != f"Bearer {KEY}":
                self._error("AUTH_BAD_APIKEY")
            return sent == f"Bearer {KEY}"

        def _base(self) -> str:
            return f"http://{self.headers.get('Host')}"

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path = self.path.split("?")[0]
            state.calls.append((self.command, path, self.headers.get("Range", "")))
            if path == "/health":
                return self._send(200, b"ok", "text/plain")
            if path == "/__stats":

                def seen(end):
                    return sum(found == end for _, found, _ in state.calls)

                return self._json(
                    {
                        "served": state.served,
                        "calls": len(state.calls),
                        "unlocks": seen("/v4/link/unlock"),
                        "redirectors": seen("/v4/link/redirector"),
                        "infos": seen("/v4/link/infos"),
                    }
                )
            if path == "/v4/hosts":
                return self._ok({"hosts": state.hosts})
            if path == "/v4/user":
                if self._authorized():
                    self._ok({"user": {"username": "compte-secret", "isPremium": state.premium}})
                return None
            if path == "/v4.1/user/hosts":
                if self._authorized():
                    self._ok({"hosts": state.quotas})
                return None
            if path.startswith("/dl/"):
                return self._file(path)
            return self._send(404, b"absent", "text/plain")

        def do_POST(self):
            path = self.path.split("?")[0]
            state.calls.append((self.command, path, ""))
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            fields = parse_qs(body.decode())
            form = {k: v[0] for k, v in fields.items()}
            if not self._authorized():
                return None
            if state.throttle and path in ("/v4/link/redirector", "/v4/link/infos"):
                return self._send(
                    429, b"trop", "text/plain", [("Retry-After", str(state.throttle))]
                )
            if path == "/v4/link/redirector":
                return self._redirector(form.get("link", ""))
            if path == "/v4/link/infos":
                return self._infos(fields.get("link[]", []))
            if path == "/v4/link/unlock":
                return self._unlock(form.get("link", ""))
            if path == "/v4/link/delayed":
                return self._delayed(form.get("id", ""))
            return self._send(404, b"absent", "text/plain")

        def _address(self, link: str, item: File) -> str:
            return f"{self._base()}/dl/{state.token(link)}/{quote(item.name)}"

        def _redirector(self, page):
            found = state.pages.get(page)
            if found is None:
                return self._error("REDIRECTOR_NOT_SUPPORTED")
            if isinstance(found, str):
                return self._error(found)
            links = []
            for link in found:
                virtual = f"{self._base()}/virtual/{hashlib.sha256(link.encode()).hexdigest()[:20]}"
                state.virtual[virtual] = link
                links.append(virtual)
            return self._ok({"links": links})

        def _infos(self, links):
            infos = []
            for link in links:
                target = state.virtual.get(link, link)
                item = state.files.get(target)
                host = target.split("/")[2] if "://" in target else ""
                known = next(
                    (n for n, h in state.hosts.items() if host in h["domains"]),
                    None,
                )
                code = (
                    "LINK_HOST_NOT_SUPPORTED"
                    if known is None
                    else "LINK_DOWN"
                    if item is None
                    else item.error
                )
                if code or item is None:
                    infos.append({"link": link, "error": {"code": code, "message": "recette"}})
                    continue
                infos.append(
                    {
                        "link": link,
                        "filename": item.name,
                        "size": item.size,
                        "host": known,
                        "hostDomain": host,
                    }
                )
            return self._ok({"infos": infos})

        def _unlock(self, link):
            link = state.virtual.get(link, link)
            item = state.files.get(link)
            if item is None:
                return self._error("LINK_DOWN")
            if item.error:
                return self._error(item.error)
            data = {"filename": item.name, "filesize": item.size, "host": "recette"}
            if item.delayed:
                # Un entier, comme l'annonce la documentation officielle.
                ident = int(hashlib.sha256(link.encode()).hexdigest()[:8], 16)
                state.delays.setdefault(str(ident), [link, item.delayed])
                return self._ok({**data, "link": "", "delayed": ident})
            return self._ok({**data, "link": self._address(link, item)})

        def _delayed(self, ident):
            found = state.delays.get(ident)
            if not found:
                return self._error("DELAYED_INVALID_ID")
            link, left = found
            found[1] = left - 1
            if left > 1:
                return self._ok({"status": 1, "time_left": left * 5})
            state.delays.pop(ident)
            return self._ok({"status": 2, "link": self._address(link, state.files[link])})

        def _file(self, path):
            _, _, token, name = path.split("/", 3)
            item = next(
                (
                    item
                    for link, item in state.files.items()
                    if token.split("-")[0] == hashlib.sha256(link.encode()).hexdigest()[:12]
                    and unquote(name) == item.name
                ),
                None,
            )
            if item is None:
                return self._send(404, b"absent", "text/plain")
            if token in state.expired:
                return self._send(410, b"perime", "text/plain")
            span = parse_range(self.headers.get("Range", ""), item.size) if item.ranges else None
            headers = [("Accept-Ranges", "bytes"), ("ETag", f'"{item.size}-{item.generation}"')]
            if span == "416":
                headers.append(("Content-Range", f"bytes */{item.size}"))
                return self._send(416, b"", "text/plain", headers)
            start, end = span if isinstance(span, tuple) else (0, item.size - 1)
            self.send_response(206 if isinstance(span, tuple) else 200)
            self.send_header("Content-Type", item.content_type)
            self.send_header("Content-Length", str(end - start + 1))
            if isinstance(span, tuple):
                self.send_header("Content-Range", f"bytes {start}-{end}/{item.size}")
            for key, value in headers:
                self.send_header(key, value)
            self.end_headers()
            if self.command == "HEAD":
                return None
            seed = f"{item.name}#{item.generation}" if item.generation else item.name
            try:
                for offset in range(start, end + 1, BLOCK):
                    chunk = content(seed, offset, min(end, offset + BLOCK - 1))
                    self.wfile.write(chunk)
                    with state.lock:
                        state.served += len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            return None

    return Handler


def serve(state: State, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), handler(state))
    server.daemon_threads = True
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--file", action="append", default=[], help="lien=nom=taille")
    args = parser.parse_args()
    state = State()
    for entry in args.file:
        link, name, size = entry.rsplit("=", 2)
        state.files[link] = File(name=name, size=int(size))
    serve(state, args.host, args.port).serve_forever()


if __name__ == "__main__":
    main()
