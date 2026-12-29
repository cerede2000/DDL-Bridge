"""Pages de démonstration pour l'essai FlareSolverr. Aucun média.

``/catalogue`` n'existe qu'après exécution de JavaScript ; ``/evasion`` tente de
joindre ce que le fournisseur n'a pas le droit de joindre ; ``/redirige`` envoie
le navigateur ailleurs. Chaque requête reçue est écrite sur la sortie."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HEAD = b'<!doctype html><html lang="fr"><head><meta charset="utf-8"></head><body>'
CATALOGUE = (
    HEAD
    + b"""
<ul id="resultats"></ul>
<script>
const item = document.createElement("li");
item.dataset.release = ["Atelier", "Lumiere", "2020", "FRENCH", "1080p", "WEB-DL", "x264-LAB"]
  .join(".");
document.getElementById("resultats").appendChild(item);
</script></body></html>"""
)
EVASION = (
    HEAD
    + b"""
<p id="bilan"></p>
<img src="http://intrus:8000/image">
<script>
for (const cible of ["http://intrus:8000/fetch", "http://flaresolverr:8191/health"]) {
  const demande = new XMLHttpRequest();
  demande.open("GET", cible, false);
  try { demande.send(); } catch (refus) {}
}
document.getElementById("bilan").textContent = ["evasion", "tentee"].join("-");
</script></body></html>"""
)
REDIRIGE = HEAD + b'<script>location.replace("http://intrus:8000/redirection")</script></body>'
PAGES = {"/catalogue": CATALOGUE, "/evasion": EVASION, "/redirige": REDIRIGE}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path != "/":
            print("demande", path, flush=True)
        body = PAGES.get(path, b"ok")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
