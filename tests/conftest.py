from __future__ import annotations

import http.client
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import httpx
import pytest

from ddl_bridge.api.app import create_app
from ddl_bridge.config import Settings
from ddl_bridge.demo import DEMO_HOSTER
from ddl_bridge.services import Services
from ddl_bridge.testing import media_server

NS = "{http://www.newznab.com/DTD/2010/feeds/attributes/}"


def start_server(handler) -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


@pytest.fixture
def media():
    """Serveur de média synthétique, distinct du bridge."""
    media_server.Handler.hits.clear()
    server, url = start_server(media_server.Handler)
    yield url
    server.shutdown()
    server.server_close()


class FakeRdt:
    """Double local de RDT Client, d'après le contrat du code amont 53f9677."""

    def __init__(self) -> None:
        self.items: dict[str, dict] = {}  # postUrl → tâche
        self.sessions: set[str] = set()
        self.logins = 0
        self.link_posts: list[dict] = []
        self.calls: list[str] = []
        self.password = "secret-rdt"
        self.drop_after_post = False  # envoi enregistré mais réponse perdue
        self.post_status: int | None = None
        self.post_body: bytes | None = None  # réponse 200 d'un intermédiaire
        self.ignore_post = False  # la demande n'atteint pas RDT
        self.expire_sessions = False
        self.denied = 403  # rdt-client 2.0.147 réel ; d'autres versions : 401
        # Découverte : RDT officiel 2.0.150 sans API de capacités.
        self.provider = "AllDebrid"
        # Compte que RDT dit utiliser chez son débrideur ; None : il ne le dit pas.
        self.user_name: str | None = "compte-secret"
        self.version = "v2.0.150"
        self.capabilities: dict | None = None  # réponse native (PR 1097)
        self.replies: dict[str, tuple[int, bytes, dict]] = {}  # chemin → réponse forcée
        # Listes publiques du débrideur, servies par le même double.
        self.hosts = {
            "rapidgator": {"domains": ["rapidgator.net", "rg.to"], "status": True},
            "1fichier": {"domains": ["1fichier.com"], "status": True},
            "turbobit": {"domains": ["turbobit.net"], "status": True},
            "nitroflare": {"domains": ["nitroflare.com", "nitro.download"], "status": True},
        }

    def discovery(self, path: str) -> tuple[int, object] | None:
        if path == "/Api/Settings/Profile":
            return 200, {
                "provider": self.provider,
                "userName": self.user_name,
                "currentVersion": self.version,
            }
        if path == "/Api/Capabilities/DirectDownloads":
            return (200, self.capabilities) if self.capabilities else (404, "Not Found")
        return None

    def add_file(self, nzb: bytes, category: str = "radarr") -> str:
        """``Sabnzbd.AddFile`` + ``DirectDownloadHelper.ParseStandIn``."""
        root = ET.fromstring(nzb)
        ns = root.tag[: root.tag.index("}") + 1] if root.tag.startswith("{") else ""
        meta = {m.get("type"): (m.text or "").strip() for m in root.findall(f"{ns}head/{ns}meta")}
        post = meta.get("x-ddl-post", "")
        assert post.startswith(("http://", "https://")), "NZB ordinaire, pas un NZB de liaison"
        if post not in self.items:  # même URL : même tâche
            self.items[post] = {
                "torrentId": f"00000000-0000-0000-0000-{len(self.items) + 1:012d}",
                "type": 2,
                "postUrl": post,
                "category": category,
                "rdName": meta.get("name"),
                "downloads": [],
                "completed": None,
                "error": None,
            }
        return self.items[post]["torrentId"]

    @staticmethod
    def status_text(item: dict) -> str:
        """``TorrentDtoMapper.GetStatusText`` (2.0.147), branches utiles."""
        if (item.get("error") or "").strip():
            return item["error"]
        if not item["downloads"]:
            return "Waiting for links" if item["completed"] is None else "Finished"
        return "Queued for downloading" if item["completed"] is None else "Finished"

    def dto(self, item: dict) -> dict:
        data = {
            "statusText": self.status_text(item),
            "downloadsCount": len(item["downloads"] or []),
            "isFile": False,
            "rdStatus": 0,
            **item,
        }
        for name in data.pop("omit", ()):
            data.pop(name, None)
        return data

    def handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body=b"", headers=None):
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def authorized(self):
                sid = self.headers.get("Cookie", "").partition("SID=")[2].split(";")[0]
                return sid in fake.sessions

            def do_GET(self):
                from urllib.parse import parse_qs, urlsplit

                parts = urlsplit(self.path)
                fake.calls.append(f"GET {parts.path}")
                if parts.path in fake.replies:
                    status, body, headers = fake.replies[parts.path]
                    return self.reply(status, body, headers)
                if parts.path == "/v4/hosts":  # API publique, sans session
                    listing = {"status": "success", "data": {"hosts": fake.hosts}}
                    return self.reply(200, json.dumps(listing).encode())
                if not self.authorized():
                    return self.reply(fake.denied)
                if found := fake.discovery(parts.path):
                    return self.reply(found[0], json.dumps(found[1]).encode())
                post = parse_qs(parts.query).get("postUrl", [""])[0]
                item = fake.items.get(post)
                if parts.path != "/Api/Torrents/Ddl" or item is None:
                    return self.reply(404, b'"No direct-download item for this post"')
                return self.reply(200, json.dumps(fake.dto(item)).encode())

            def do_POST(self):
                fake.calls.append(f"POST {self.path}")
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/Api/Authentication/Login":
                    if body != {"userName": "bridge", "password": fake.password}:
                        return self.reply(400, b'"Invalid credentials"')
                    fake.logins += 1
                    sid = f"s{fake.logins}"
                    fake.sessions.add(sid)
                    return self.reply(200, headers={"Set-Cookie": f"SID={sid}; path=/; httponly"})
                if fake.expire_sessions:
                    fake.expire_sessions = False
                    fake.sessions.clear()
                if not self.authorized():
                    return self.reply(fake.denied)
                assert self.path == "/Api/Torrents/DdlLinks"
                fake.link_posts.append(body)
                assert isinstance(body["links"], str)
                item = next(i for i in fake.items.values() if i["torrentId"] == body["torrentId"])
                if fake.post_status:
                    return self.reply(fake.post_status, b'"refus simule"')
                if fake.ignore_post:
                    return self.reply(200, fake.post_body or b"")
                if item["downloads"]:
                    return self.reply(400, b'"Links were already added to this item"')
                item["downloads"] = [{"path": x} for x in body["links"].split("\n")]
                if fake.drop_after_post:
                    fake.drop_after_post = False
                    self.close_connection = True
                    return None
                return self.reply(200, json.dumps({"torrentId": body["torrentId"]}).encode())

        return Handler


@pytest.fixture
def rdt():
    fake = FakeRdt()
    server, url = start_server(fake.handler())
    fake.url = url
    yield fake
    server.shutdown()
    server.server_close()


def make_settings(tmp_path, **overrides) -> Settings:
    values = {
        "data_dir": tmp_path / "data",
        "config_dir": tmp_path / "config",
        "internal_url": "http://ddl-bridge:8787",
        "public_url": "http://bridge.test",
        "cinemeta_enabled": False,
        "wikidata_enabled": False,
        "demo": True,
        "newznab_api_key": "nzb-key",
        "admin_api_key": "admin-key",
        "stremio_token": "stremio-token-0123456789",
        "rdt_supported_hosters": (DEMO_HOSTER, "1fichier.com", "rapidgator.net"),
        "rdt_poll_seconds": 0.01,
        # Aucun test ne joint une API publique réelle.
        "alldebrid_api_url": "http://127.0.0.1:1",
        "realdebrid_api_url": "http://127.0.0.1:1",
        "torbox_api_url": "http://127.0.0.1:1",
        "debridlink_api_url": "http://127.0.0.1:1",
    }
    values.update(overrides)
    return Settings(**values)


def browse_through(body: dict) -> bytes:
    """Ce que fait le navigateur de FlareSolverr : demander la page au filtre
    que le bridge lui impose. Les doubles s'en servent pour passer par le vrai."""
    proxy = urlsplit(body["proxy"]["url"])
    client = http.client.HTTPConnection(proxy.hostname, proxy.port, timeout=5)
    try:
        target = body["url"]
        if target.startswith("https://"):
            client.request("CONNECT", f"{urlsplit(target).hostname}:443")
        else:
            client.request("GET", target)
        return client.getresponse().read()
    except (OSError, http.client.HTTPException):
        return b""
    finally:
        client.close()


def catalog_provider(tmp_path, releases, name="catalogue", **extra) -> dict:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"version": 1, "releases": releases}), encoding="utf-8")
    return {
        "id": name,
        "type": "json_catalog",
        "enabled": True,
        "private_hosts": ["127.0.0.1"],
        "config": {"path": str(path), "refresh_seconds": 0},
        **extra,
    }


class Bridge:
    def __init__(self, services: Services, client: httpx.AsyncClient) -> None:
        self.services = services
        self.client = client

    async def newznab(self, **params):
        params.setdefault("apikey", "nzb-key")
        response = await self.client.get("/api", params=params)
        return ET.fromstring(response.content)

    async def items(self, **params) -> list[ET.Element]:
        return (await self.newznab(**params)).findall("channel/item")

    async def titles(self, **params) -> list[str]:
        return [i.findtext("title") for i in await self.items(**params)]

    async def streams(self, content_id: str, kind: str = "movie", token="stremio-token-0123456789"):
        response = await self.client.get(f"/{token}/stream/{kind}/{content_id}.json")
        return response.json()["streams"]

    async def nzb(self, item: ET.Element, method: str = "GET") -> httpx.Response:
        url = item.find("enclosure").get("url")
        return await self.client.request(method, url.replace("http://ddl-bridge:8787", ""))


@pytest.fixture
async def bridge_factory(tmp_path):
    opened = []

    async def build(providers: list[dict], **settings) -> Bridge:
        services = Services(make_settings(tmp_path, **settings), providers)
        await services.registry.start()
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(services)), base_url="http://bridge.test"
        )
        opened.append((services, client))
        return Bridge(services, client)

    yield build
    for services, client in opened:
        await client.aclose()
        await services.close()


@pytest.fixture
async def bridge(bridge_factory, tmp_path, media):
    """Bridge de démonstration branché sur le serveur de média local."""
    from ddl_bridge.demo import demo_provider

    return await bridge_factory([demo_provider(tmp_path / "demo", media)])


async def wait_until(predicate, timeout: float = 3.0) -> None:
    import asyncio

    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end, "délai dépassé"
        await asyncio.sleep(0.02)
