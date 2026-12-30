"""Serveur de test distinct : média synthétique, playlist et pages piégées.

Sert uniquement au laboratoire et aux tests ; le bridge ne sert jamais de média.
"""

from __future__ import annotations

import argparse
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

SAMPLE = Path(__file__).parent / "assets" / "sample.mp4"

# Reproduction synthétique de la page « Lien protégé » : widget au statut
# « Succès ! » et bouton « Continuer », sans destination finale accessible.
PROTECTED_PAGE = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><title>Lien protégé</title></head>
<body>
<h1>Lien protégé</h1>
<p>Ce lien est protégé par captcha</p>
<div class="cf-turnstile" data-sitekey="0x0000000000000000000000">
  <span>Succès !</span> <small>Cloudflare</small>
</div>
<form method="post" action=""><button type="submit">Continuer</button></form>
</body></html>"""

# Page sans protection dont le lien n'apparaît qu'après exécution de JavaScript.
JS_PAGE = """<!doctype html><html lang="fr"><head><meta charset="utf-8"></head><body>
<noscript>JavaScript est nécessaire.</noscript><div id="cible"></div>
<script>
const a = document.createElement("a");
a.href = "/media/demo.mp4";
a.textContent = "Fichier";
document.getElementById("cible").appendChild(a);
</script></body></html>"""

PLAYLIST = (
    "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\nseg0.ts\n#EXT-X-ENDLIST\n"
)


class Handler(BaseHTTPRequestHandler):
    server_version = "ddl-bridge-testmedia"
    hits: ClassVar[list[tuple[str, str, str]]] = []  # (méthode, chemin, Range)

    def log_message(self, fmt, *args):  # silencieux
        pass

    def _send(self, status: int, body: bytes, content_type: str, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):
        if self.path.startswith("/head-empty/"):
            self.send_response(200)
            self.end_headers()
            return
        self.do_GET()

    def do_GET(self):
        path = self.path.split("?")[0]
        type(self).hits.append((self.command, path, self.headers.get("Range", "")))
        if path == "/health":
            return self._send(200, b"ok", "text/plain")
        sized = re.fullmatch(r"/sized/(\d{3,7})/[\w.-]+", path)
        if sized:  # deux tailles différentes : deux fichiers différents
            return self._media(int(sized.group(1)))
        if path.startswith(("/media/", "/head-empty/")):
            return self._media()
        if path.startswith("/needs-agent/"):  # fichier qui exige un en-tête sans secret
            if self.headers.get("User-Agent") != "FixturePlayer/1.0":
                return self._send(403, b"agent", "text/plain")
            return self._media()
        if path.startswith("/private/"):
            if self.headers.get("Authorization") != "Bearer media-secret":
                return self._send(401, b"auth", "text/plain")
            return self._media()
        if path.startswith("/protected/"):
            return self._send(200, PROTECTED_PAGE.encode(), "text/html; charset=utf-8")
        if path == "/page":
            return self._send(200, b"<html><body>Une page web.</body></html>", "text/html")
        if path == "/fake-video.mp4":
            return self._send(200, b"<!DOCTYPE html><html><body>404</body></html>", "video/mp4")
        if path == "/hls/index.m3u8":
            return self._send(200, PLAYLIST.encode(), "application/vnd.apple.mpegurl")
        if path == "/meta-refresh":
            body = b'<html><meta http-equiv="refresh" content="0; url=/media/demo.mp4"></html>'
            return self._send(200, body, "text/html")
        match = re.fullmatch(r"/status/(\d{3})", path)
        if match:
            status = int(match.group(1))
            extra = {"Retry-After": "120"} if status == 429 else {}
            return self._send(status, b"", "text/plain", extra)
        match = re.fullmatch(r"/redirect/(\d+)", path)
        if match:
            left = int(match.group(1))
            target = "/media/demo.mp4" if left <= 1 else f"/redirect/{left - 1}"
            return self._send(302, b"", "text/plain", {"Location": target})
        if path == "/redirect-metadata":
            return self._send(
                302, b"", "text/plain", {"Location": "http://169.254.169.254/latest/meta-data/"}
            )
        if path == "/no-range":
            if self.headers.get("Range"):
                return self._send(416, b"", "video/mp4")
            return self._media()
        if path == "/js-page":
            return self._send(200, JS_PAGE.encode(), "text/html; charset=utf-8")
        if path == "/loop":
            return self._send(302, b"", "text/plain", {"Location": "/loop"})
        return self._send(404, b"not found", "text/plain")

    def _media(self, size: int = 0):
        data = SAMPLE.read_bytes()
        if size:
            data = (data + bytes(size))[:size]
        headers = {"Accept-Ranges": "bytes"}
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if not match:
            return self._send(200, data, "video/mp4", headers)
        start = int(match.group(1))
        end = min(int(match.group(2)) if match.group(2) else len(data) - 1, len(data) - 1)
        if start >= len(data) or end < start:
            headers["Content-Range"] = f"bytes */{len(data)}"
            return self._send(416, b"", "video/mp4", headers)
        headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
        return self._send(206, data[start : end + 1], "video/mp4", headers)


def serve(host: str = "0.0.0.0", port: int = 8080) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    serve(args.host, args.port).serve_forever()


if __name__ == "__main__":
    main()
