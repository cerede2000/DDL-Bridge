"""DOUBLE de turnsolver pour la recette : ``/health`` et ``/v1``.

SIMULÉ : turnsolver n'exécute pas encore le JavaScript d'une page sans
vérification (voir docs/TURNSOLVER.md). Ce double demande la page au faux site
puis ajoute ce que son script écrirait. La recette prouve la logique du bridge
et du fournisseur, pas l'exécution de JavaScript.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import sites

AGENT = "Mozilla/5.0 Chrome/140.0 (double turnsolver)"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/health":
            return self.send(404, {"error": "not found"})
        return self.send(200, {"status": "ok", "version": "double", "addons": []})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        url = request.get("url", "")
        if self.path != "/v1" or request.get("cmd") != "request.get":
            return self.send(500, {"status": "error", "message": "commande non simulée"})
        print("demande", url, flush=True)
        status, html, final = self.fetch(url)
        if status == 200:
            html = self.execute(final, html)
        solution = {
            "url": final,
            "status": status,
            "headers": {},
            "response": html,
            "cookies": [],
            "userAgent": AGENT,
        }
        answer = {"status": "ok", "message": "Challenge solved!", "solution": solution}
        return self.send(200, answer)

    def fetch(self, url: str) -> tuple[int, str, str]:
        asked = urllib.request.Request(url, headers={"User-Agent": AGENT})
        try:
            with urllib.request.urlopen(asked, timeout=20) as response:
                return response.status, response.read().decode(), response.url
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode(), exc.url

    def execute(self, url: str, html: str) -> str:
        _, site, _, ref = urlsplit(url).path.split("/")
        episode = int(ref.rsplit("e", 1)[1])
        behaviour = next(b for e, s, b in sites.occurrences() if (e, s) == (episode, site))
        return html.replace("</body>", sites.rendered(episode, behaviour) + "</body>")


if __name__ == "__main__":
    print("double turnsolver prêt", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8191), Handler).serve_forever()
