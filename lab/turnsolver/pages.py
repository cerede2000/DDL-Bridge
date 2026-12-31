"""Pages de démonstration pour l'essai turnsolver. Aucun média.

``/catalogue`` se présente comme un écran de vérification que son JavaScript
lève : turnsolver ne lance son navigateur que dans ce cas. ``/sans-defi``
n'écrit sa liste qu'en JavaScript, sans vérification : turnsolver ne l'exécute
pas. ``/redirige`` envoie le navigateur ailleurs. Chaque requête reçue est
écrite sur la sortie."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HEAD = (
    b'<!doctype html><html lang="fr"><head><meta charset="utf-8">'
    b"<title>Just a moment...</title></head><body>"
)
PLAIN = HEAD.replace(b"Just a moment...", b"Catalogue")
LISTE = b"""
<ul id="resultats"></ul>
<script>
window.setTimeout(function () {
  const item = document.createElement("li");
  item.dataset.release = ["Atelier", "Lumiere", "2020", "FRENCH", "1080p", "WEB-DL", "x264-LAB"]
    .join(".");
  document.getElementById("resultats").appendChild(item);
  document.title = "Catalogue";
}, 1000);
</script></body></html>"""
REDIRIGE = HEAD + b'<script>location.replace("http://intrus:8000/redirection")</script></body>'
PAGES = {"/catalogue": HEAD + LISTE, "/sans-defi": PLAIN + LISTE, "/redirige": REDIRIGE}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path != "/":
            print("demande", path, flush=True)
        body = PAGES.get(path, b"<p>ok</p>")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
