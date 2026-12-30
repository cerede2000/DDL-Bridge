"""Ce que des lecteurs reçoivent vraiment des flux du bridge.

Chaîne réelle : DDL Bridge (image donnée), AIOStreams (sans proxy, proxy
intégré, MediaFlow) et un lecteur réel (ffmpeg : lecture puis saut). Les médias
sont des mires générées ici. Le bridge ne doit servir que des adresses.

    DDL_BRIDGE_IMAGE=ddl-bridge-fr:sha-… python3 lab/players/run.py [--keep]

Les noms du réseau Docker doivent résoudre vers la boucle locale, où les ports
sont publiés (/etc/hosts : ``127.0.0.1 ddl-bridge.test players-media.test
aiostreams.test mediaflow.test``).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
TOKEN = "lab-stremio-token-000000"
BRIDGE = "http://ddl-bridge.test:8787"
MEDIA = "http://players-media.test:8080"
AIO = "http://aiostreams.test:3000"
AGENT = "FixturePlayer/1.0"
NAMES = ("ddl-bridge.test", "players-media.test", "aiostreams.test", "mediaflow.test")
# (identifiant, libellé, adresse, champs du lien)
CASES = (
    ("tt9100001", "HTTP direct", "/direct/film.mp4", {}),
    ("tt9100002", "HTTP avec en-tête", "/agent/film.mp4", {"headers": {"User-Agent": AGENT}}),
    ("tt9100003", "HLS relatif", "/hls-rel/index.m3u8", {}),
    ("tt9100004", "HLS absolu", "/hls-abs/index.m3u8", {}),
    ("tt9100005", "HLS avec en-tête", "/hls-agent/index.m3u8", {"headers": {"User-Agent": AGENT}}),
    ("tt9100006", "adresse temporaire", "/temp/film.mp4?exp={later}", {"expires_at": "{later}"}),
    ("tt9100007", "redirection", "/redirect/film.mp4", {}),
)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


manual = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def run(*command: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, **kwargs)


def generate(media: Path) -> None:
    (media / "hls").mkdir(parents=True)
    film = str(media / "film.mp4")
    for command in (
        [
            *("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25"),
            *("-f", "lavfi", "-i", "sine=frequency=440", "-t", "20", "-c:v", "libx264"),
            *("-pix_fmt", "yuv420p", "-g", "50", "-c:a", "aac", "-movflags", "+faststart", film),
        ],
        [
            *("ffmpeg", "-v", "error", "-i", film, "-c", "copy", "-f", "hls", "-hls_time", "4"),
            *("-hls_playlist_type", "vod", "-hls_segment_filename", str(media / "hls/seg%d.ts")),
            str(media / "hls/index.m3u8"),
        ],
    ):
        subprocess.run(command, check=True)
    media.chmod(0o755)
    (media / "hls").chmod(0o755)
    for path in media.rglob("*.*"):
        path.chmod(0o644)


def catalog() -> None:
    later = str(int(time.time()) + 3600)
    releases = []
    for ident, label, path, extra in CASES:
        name = f"Lecteur.{ident}.2020.FRENCH.1080p.WEB.x264-DEMO"
        link = {"url": MEDIA + path.replace("{later}", later), "package": "direct"}
        if path.endswith(".mp4") or ".mp4?" in path:
            link["filename"] = f"{name}.mp4"
        link.update(
            {k: int(later) if v == "{later}" else v for k, v in extra.items()},
        )
        releases.append(
            {"id": ident, "name": name, "title": label, "imdb_id": ident, "links": [link]}
        )
    target = HERE / "config/catalog.json"
    target.write_text(json.dumps({"version": 1, "releases": releases}, indent=1), "utf-8")
    target.chmod(0o644)


def request(url: str, method: str = "GET", headers: dict | None = None, follow: bool = True):
    found = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with (opener if follow else manual).open(found, timeout=30) as response:
            return response.status, dict(response.headers), response.read(65536)
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), b""
    except OSError as error:
        return 0, {"error": type(error).__name__}, b""


def post(url: str, body: dict) -> dict:
    found = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    with opener.open(found, timeout=60) as response:
        return json.loads(response.read())


def wait(url: str) -> None:
    for _ in range(90):
        if request(url)[0]:
            return
        time.sleep(2)
    raise SystemExit(f"injoignable : {url}")


def aiostreams(proxy: dict | None = None) -> str:
    config = {
        "presets": [
            {
                "type": "custom",
                "instanceId": "ddl",
                "enabled": True,
                "options": {
                    "name": "DDL Bridge",
                    "manifestUrl": f"{BRIDGE}/{TOKEN}/manifest.json",
                    "timeout": 15000,
                    "resources": ["stream"],
                },
            }
        ],
        "formatter": {"id": "gdrive"},
        "sortCriteria": {"global": []},
    }
    if proxy:
        config["proxy"] = {"enabled": True, "publicIp": "203.0.113.1", **proxy}
    user = post(f"{AIO}/api/v1/user", {"config": config, "password": "lab-password"})["data"]
    return f"{AIO}/stremio/{user['uuid']}/{user['encryptedPassword']}/stream"


def frames(url: str, headers: dict, start: int = 0) -> int:
    """Images décodées par ffmpeg à partir de ``start`` secondes."""
    command = ["ffmpeg", "-v", "error", "-nostdin", "-rw_timeout", "15000000"]
    if headers:
        command += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    if start:
        command += ["-ss", str(start)]
    command += ["-i", url, "-t", "3", "-map", "0:v:0", "-f", "null", "-"]
    command += ["-progress", "pipe:1", "-nostats"]
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    try:
        done = run(*command, env=env, timeout=60)
    except subprocess.TimeoutExpired:
        return 0
    found = [line.split("=")[1] for line in done.stdout.splitlines() if line.startswith("frame=")]
    return int(found[-1]) if found and done.returncode == 0 else 0


def probe(stream: dict) -> dict:
    hints = stream.get("behaviorHints") or {}
    headers = (hints.get("proxyHeaders") or {}).get("request") or {}
    url = stream["url"]
    head = request(url, "HEAD", headers)[0]
    ranged = request(url, "GET", {**headers, "Range": "bytes=0-99"})[0]
    result = {
        "head": head,
        "range": ranged,
        "lecture": frames(url, headers),
        "saut": frames(url, headers, 12),
        "en_tetes_demandes": sorted(headers),
        "via": url.split("/")[2],
    }
    if headers:  # un lecteur qui ignore proxyHeaders
        result["sans_en_tetes"] = frames(url, {})
    return result


def main(arguments: list[str]) -> int:
    missing = [n for n in NAMES if n not in Path("/etc/hosts").read_text()]
    if missing:
        print(f"/etc/hosts : ajouter « 127.0.0.1 {' '.join(missing)} »", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as scratch:
        media = Path(scratch) / "media"
        generate(media)
        Path(scratch).chmod(0o755)
        catalog()
        env = {**os.environ, "MEDIA_DIR": str(media)}
        compose = ["docker", "compose", "-f", str(HERE / "compose.yaml")]
        run("docker", "network", "create", "ddl-lab")
        try:
            subprocess.run([*compose, "up", "-d", "--wait", "--quiet-pull"], env=env, check=True)
            for url in (f"{BRIDGE}/health", f"{MEDIA}/health", f"{AIO}/api/v1/status"):
                wait(url)
            wait("http://mediaflow.test:8888/health")
            chains = {
                "bridge": f"{BRIDGE}/{TOKEN}/stream",
                "AIOStreams": aiostreams(),
                "AIOStreams, proxy intégré": aiostreams(
                    {"id": "builtin", "credentials": "lab:lab-proxy-password"}
                ),
                "AIOStreams, MediaFlow": aiostreams(
                    {
                        "id": "mediaflow",
                        "url": "http://mediaflow.test:8888",
                        "credentials": "lab-mediaflow-password",
                    }
                ),
            }
            report: dict[str, dict] = {}
            for ident, label, *_ in CASES:
                for chain, base in chains.items():
                    status, _, body = request(f"{base}/movie/{ident}.json")
                    streams = json.loads(body)["streams"] if status == 200 else []
                    streams = [s for s in streams if s.get("url")]
                    report.setdefault(label, {})[chain] = (
                        probe(streams[0]) if streams else {"flux": 0, "reponse": status}
                    )
                    print(f"{label:20} {chain:28} {json.dumps(report[label][chain])}", flush=True)
            # Ce que le bridge a lui-même demandé aux médias : des sondes seulement.
            logs = run(*compose, "logs", "--no-log-prefix", "players-media", env=env).stderr
            logs += run(*compose, "logs", "--no-log-prefix", "players-media", env=env).stdout
            address = run(*compose, "exec", "-T", "ddl-bridge", "hostname", "-i", env=env).stdout
            own = [line for line in logs.splitlines() if f"client={address.strip()} " in line]
            unbounded = [line for line in own if line.startswith("GET") and "range=-" in line]
            print(f"demandes du bridge aux médias : {len(own)}, dont sans plage : {len(unbounded)}")
            for line in sorted(
                {line.split(" client=")[0] + " " + line.split()[-1] for line in own}
            ):
                print("  ", line)
        finally:
            if "--keep" not in arguments:
                subprocess.run([*compose, "down"], env=env, check=False)
            (HERE / "config/catalog.json").unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
