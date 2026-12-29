"""DOUBLE de RDT Client 2.0.147 pour la recette : mêmes routes et mêmes réponses
que celles dont le bridge dépend, aucune tâche réelle, aucun débrideur.

``/_add`` joue ``Sabnzbd.AddFile``, ``/_drop`` perd la prochaine réponse après
avoir accepté les liens, ``/_state`` dit ce qui a été reçu.
"""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

ITEMS: dict[str, dict] = {}  # postUrl → tâche
POSTS: list[dict] = []
SESSIONS: set[str] = set()
DROP = [False]
NATIVE = [False]  # /_native : RDT Client avec l'endpoint de capacités (PR 1097)

PROFILE = {"provider": "AllDebrid", "userName": "compte-fictif", "currentVersion": "v2.0.150"}
CAPABILITIES = {
    "provider": "AllDebrid",
    "directDownloadsSupported": True,
    "status": "available",
    "accountSpecific": False,
    "hosters": [{"name": "recette", "domains": ["hoster.invalid"], "status": "available"}],
}


def add(nzb: bytes, category: str) -> str:
    root = ET.fromstring(nzb)
    ns = root.tag[: root.tag.index("}") + 1]
    meta = {m.get("type"): (m.text or "").strip() for m in root.findall(f"{ns}head/{ns}meta")}
    post = meta["x-ddl-post"]
    if post not in ITEMS:  # même URL : même tâche
        ITEMS[post] = {
            "torrentId": f"00000000-0000-0000-0000-{len(ITEMS) + 1:012d}",
            "type": 2,
            "postUrl": post,
            "category": category,
            "rdName": meta.get("name"),
            "downloads": [],
            "completed": None,
            "error": None,
        }
    return post


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status: int, body: object = b"", **headers):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorized(self) -> bool:
        return self.headers.get("Cookie", "").partition("SID=")[2].split(";")[0] in SESSIONS

    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path == "/_state":
            return self.reply(200, {"items": list(ITEMS.values()), "posts": POSTS})
        print("GET", parts.path, flush=True)
        if not self.authorized():
            return self.reply(403)
        if parts.path == "/Api/Settings/Profile":
            return self.reply(200, PROFILE)
        if parts.path == "/Api/Capabilities/DirectDownloads":
            return self.reply(200, CAPABILITIES) if NATIVE[0] else self.reply(404, "Not Found")
        item = ITEMS.get(parse_qs(parts.query).get("postUrl", [""])[0])
        if parts.path != "/Api/Torrents/Ddl" or item is None:
            return self.reply(404, "No direct-download item for this post")
        status = "Queued for downloading" if item["downloads"] else "Waiting for links"
        extra = {
            "statusText": status,
            "downloadsCount": len(item["downloads"]),
            "isFile": False,
            "rdStatus": 0,
        }
        return self.reply(200, {**item, **extra})

    def do_POST(self):
        parts = urlsplit(self.path)
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if parts.path == "/_add":
            category = parse_qs(parts.query).get("category", ["sonarr"])[0]
            return self.reply(200, {"postUrl": add(raw, category)})
        if parts.path == "/_native":
            NATIVE[0] = True
            return self.reply(200)
        if parts.path == "/_drop":
            DROP[0] = True
            return self.reply(200)
        print("POST", parts.path, flush=True)
        body = json.loads(raw)
        if parts.path == "/Api/Authentication/Login":
            if body != {"userName": "bridge", "password": os.environ["RDT_PASSWORD"]}:
                return self.reply(400, "Invalid credentials")
            sid = f"s{len(SESSIONS) + 1}"
            SESSIONS.add(sid)
            return self.reply(200, Set_Cookie=f"SID={sid}; path=/; httponly")
        if not self.authorized():
            return self.reply(403)
        if parts.path != "/Api/Torrents/DdlLinks":
            return self.reply(404)
        POSTS.append(body)
        item = next(i for i in ITEMS.values() if i["torrentId"] == body["torrentId"])
        if item["downloads"]:
            return self.reply(400, "Links were already added to this item")
        item["downloads"] = [{"path": link} for link in body["links"].split("\n")]
        if DROP[0]:
            DROP[0] = False
            self.close_connection = True  # accepté, réponse perdue
            return None
        return self.reply(200, {"torrentId": body["torrentId"]})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 6500), Handler).serve_forever()
