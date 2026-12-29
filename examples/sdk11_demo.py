"""Le contrat SDK 1.1 exécuté de bout en bout, sans réseau extérieur.

    uv run python examples/sdk11_demo.py

Le plugin ``example_render`` est chargé par le vrai registre et interrogé par le
vrai moteur, contre un faux site local. FlareSolverr n'est pas configuré : la
page qui exige JavaScript montre donc l'erreur typée que le plugin doit remonter.
Aucun compte, aucun lien, aucun téléchargement.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from ddl_bridge.config import Settings
from ddl_bridge.profiles import Profile
from ddl_bridge.sdk import SDK_VERSION, MediaType, SearchQuery
from ddl_bridge.services import Services

PLUGIN = Path(__file__).parent / "providers" / "example_render"

PAGES = {
    "/direct": (200, "application/json", {"results": [{"ref": "r1", "title": "Film.2026.VFF"}]}),
    "/verification": (
        422,
        "application/json",
        {"code": "validation_failed", "errors": {"turnstileToken": ["requis"]}},
    ),
    "/champ": (422, "application/json", {"code": "validation_failed", "errors": {"page": ["?"]}}),
    "/javascript": (200, "text/html", '<div data-catalog-app="javascript"></div>'),
}


class Site(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        status, kind, body = PAGES[self.path]
        data = (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def instance(name: str, url: str) -> dict:
    return {
        "id": name,
        "type": "example_render",
        "enabled": True,
        "trusted": True,
        "private_hosts": ["127.0.0.1"],  # le faux site est local
        "allow_render": True,
        "config": {"catalog_url": url},
    }


async def run(root: Path, base: str) -> None:
    shutil.copytree(PLUGIN, root / "config" / "providers" / "example_render")
    providers = [instance(path[1:], base + path) for path in PAGES]
    (root / "config" / "providers.yaml").write_text(
        yaml.safe_dump({"providers": providers}), encoding="utf-8"
    )
    settings = Settings(
        data_dir=root / "data",
        config_dir=root / "config",
        internal_url="http://ddl-bridge:8787",
        public_url="http://bridge.test",
        cinemeta_enabled=False,
        demo=False,
        flaresolverr_enabled=False,
    )
    services = Services(settings)
    try:
        query = SearchQuery(text="Film", media_type=MediaType.MOVIE)
        result = await services.engine.search(Profile(), query, refresh=True)
        print(f"SDK {SDK_VERSION}")
        for report in sorted(result.reports, key=lambda r: r.provider):
            line = f"{report.provider:<13} état={report.status:<22} publiés={report.kept}"
            if report.operation:
                line += f" motif={report.operation['reason']}"
                if report.operation.get("render_failure"):
                    line += f"/{report.operation['render_failure']}"
            if report.interaction:
                line += f" interaction={report.interaction['reason']}"
            print(line)
    finally:
        await services.close()


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as folder:
            asyncio.run(run(Path(folder), f"http://127.0.0.1:{server.server_address[1]}"))
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
