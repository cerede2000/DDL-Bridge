"""Médias synthétiques pour l'essai des lecteurs : direct, en-têtes exigés, HLS
à segments relatifs ou absolus, adresse temporaire, redirection. Chaque demande
est journalisée (chemin, client, en-tête reçu ou non), sans valeur d'en-tête.

Les fichiers sont générés par ``run.py`` (mire ffmpeg) : aucun contenu réel.
"""

from __future__ import annotations

import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(os.environ.get("MEDIA_ROOT", "/media"))
BASE = os.environ.get("MEDIA_URL", "http://players-media.test:8080")
AGENT = "FixturePlayer/1.0"
TYPES = {".mp4": "video/mp4", ".ts": "video/mp2t", ".m3u8": "application/vnd.apple.mpegurl"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parts = urlsplit(self.path)
        path = parts.path
        agent = self.headers.get("User-Agent") == AGENT
        print(
            f"{self.command} {path} client={self.client_address[0]} agent={int(agent)} "
            f"range={self.headers.get('Range', '-')}",
            file=sys.stderr,
            flush=True,
        )
        if path == "/health":
            return self._send(200, b"ok", "text/plain")
        if path.startswith(("/agent/", "/hls-agent/")) and not agent:
            return self._send(403, b"agent", "text/plain")
        if path.startswith("/temp/"):
            until = parse_qs(parts.query).get("exp", ["0"])[0]
            if not until.isdigit() or int(until) < time.time():
                return self._send(403, b"expire", "text/plain")
        if path.startswith("/redirect/"):
            return self._send(302, b"", "text/plain", {"Location": "/direct/film.mp4"})
        match = re.fullmatch(r"/(direct|agent|temp)/[\w.-]+\.mp4", path)
        if match:
            return self._file(ROOT / "film.mp4")
        match = re.fullmatch(r"/(hls-rel|hls-abs|hls-agent)/([\w-]+\.(m3u8|ts))", path)
        if match:
            found = ROOT / "hls" / match.group(2)
            if not found.is_file():
                return self._send(404, b"absent", "text/plain")
            if match.group(1) == "hls-abs" and found.suffix == ".m3u8":
                text = re.sub(r"(?m)^(seg[\w-]*\.ts)$", rf"{BASE}/hls-abs/\1", found.read_text())
                return self._send(200, text.encode(), TYPES[".m3u8"])
            return self._file(found)
        return self._send(404, b"absent", "text/plain")

    def _file(self, path: Path):
        data = path.read_bytes()
        kind = TYPES[path.suffix]
        headers = {"Accept-Ranges": "bytes"}
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if not match:
            return self._send(200, data, kind, headers)
        start = int(match.group(1))
        end = min(int(match.group(2)) if match.group(2) else len(data) - 1, len(data) - 1)
        if start >= len(data) or end < start:
            headers["Content-Range"] = f"bytes */{len(data)}"
            return self._send(416, b"", kind, headers)
        headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
        return self._send(206, data[start : end + 1], kind, headers)

    def _send(self, status, body, kind, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
