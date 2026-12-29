"""Page de démonstration pour l'essai FlareSolverr : le catalogue n'existe
qu'après exécution de JavaScript. Aucun média."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CATALOGUE = b"""<!doctype html><html lang="fr"><head><meta charset="utf-8"></head><body>
<ul id="resultats"></ul>
<script>
const item = document.createElement("li");
item.dataset.release = ["Atelier", "Lumiere", "2020", "FRENCH", "1080p", "WEB-DL", "x264-LAB"]
  .join(".");
document.getElementById("resultats").appendChild(item);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        found = self.path.split("?")[0] == "/catalogue"
        body = CATALOGUE if found else b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
