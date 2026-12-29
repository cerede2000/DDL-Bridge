"""Relais HTTP entre Prowlarr et le bridge : note chaque page demandée.

Ne journalise ni la clé d'API ni aucune adresse de fichier.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TARGET = "http://ddl-bridge:8787"
NS = "{http://www.newznab.com/DTD/2010/feeds/attributes/}"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        started = time.monotonic()
        try:
            with opener.open(TARGET + self.path, timeout=120) as response:
                status, headers, body = response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            status, headers, body = error.code, error.headers, error.read()
        self.send_response(status)
        for name in ("Content-Type", "Retry-After"):
            if headers.get(name):
                self.send_header(name, headers[name])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        params.pop("apikey", None)
        if params.get("t") == "caps" or not params.get("t"):
            return
        line = {
            k: params[k]
            for k in params
            if k in ("t", "q", "imdbid", "tmdbid", "season", "ep", "offset", "limit")
        }
        line |= {"status": status, "duration_s": round(time.monotonic() - started, 2)}
        if status == 200:
            root = ET.fromstring(body)
            info = root.find(f"channel/{NS}response")
            line |= {
                "items": len(root.findall("channel/item")),
                "total": None if info is None else int(info.get("total")),
                "qualification": headers.get("X-DDL-Qualification-Status"),
                "exact": headers.get("X-DDL-Total-Exact"),
            }
        print(json.dumps(line), flush=True)

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), Handler).serve_forever()
