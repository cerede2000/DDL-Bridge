"""Configure le banc par les API officielles et vérifie la chaîne réelle :
Prowlarr → Sonarr/Radarr → RDT Client (addfile) → remise des liens par le bridge,
puis AIOStreams pour la remise au lecteur. Bibliothèque standard uniquement.

Toute assertion non tenue termine le script avec un code non nul.
"""

from __future__ import annotations

import http.cookiejar
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

COMPOSE = ["docker", "compose", "-f", str(Path(__file__).with_name("compose.yaml"))]
RDT = {"userName": "lab", "password": "Lab-password-1"}
TOKEN = "lab-stremio-token-000000"
BRIDGE = "http://127.0.0.1:18787"
ADMIN_KEY = "lab-admin-key"
DDL_HOSTER = "https://hoster.demo.invalid/"
# Catégorie de chaque Arr → début du nom de la release qu'il doit avoir prise.
EXPECTED = {"radarr": "Sintel.2010.", "sonarr": "Pioneer.One.S01E01."}
# Noms du réseau Docker → ports publiés sur la boucle locale.
PUBLISHED = {
    "http://media:8080": "http://127.0.0.1:18788",
    "http://ddl-bridge:8787": BRIDGE,
}
# Médias du banc qui exigent un en-tête (lab/config) : l'un sans secret, remis au
# lecteur ; l'autre secret, jamais remis.
AGENT_CONTENT = "movie/tt9999998"
AGENT_NAME = "Lab.Agent.2020."
AGENT = {"User-Agent": "FixturePlayer/1.0"}
AGENT_URL = "http://media:8080/needs-agent/Lab.Agent.2020.FRENCH.1080p.WEB-DL.x264-DEMO.mp4"
PRIVATE_CONTENT = "movie/tt9999999"
SECRETS = ("media-secret", "Bearer ")
PROXY_AUTH = "lab:lab-proxy-password"  # AIOSTREAMS_AUTH du banc
# Aucun proxy entre ce script et les ports locaux du banc.
opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
)


def call(url: str, body=None, method: str | None = None, key: str = "", timeout: int = 90):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if key:
        request.add_header("X-Api-Key", key)
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        raise RuntimeError(
            f"{method or 'GET'} {url} : {error.code} {error.read()[:600]!r}"
        ) from None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode()


def wait(label: str, probe, seconds: int = 180):
    end = time.monotonic() + seconds
    last = None
    while time.monotonic() < end:
        try:
            value = probe()
            if value:
                return value
        except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
            last = error
        time.sleep(3)
    raise SystemExit(f"ÉCHEC : {label} ({last})")


def fail(problems: list[str]) -> None:
    for problem in problems:
        print(f"ÉCHEC {problem}")
    raise SystemExit(f"ÉCHEC : {len(problems)} assertion(s) non tenue(s)")


def compose(*args: str) -> str:
    return subprocess.run([*COMPOSE, *args], check=True, capture_output=True, text=True).stdout


def api_key(service: str) -> str:
    config = wait(
        f"clé de {service}", lambda: compose("exec", "-T", service, "cat", "/config/config.xml")
    )
    return config.split("<ApiKey>")[1].split("</ApiKey>")[0]


def from_schema(base: str, key: str, resource: str, implementation: str, fields: dict, **extra):
    """Crée une ressource à partir du schéma officiel, sauf si elle existe."""
    for existing in call(f"{base}/{resource}", key=key):
        if existing["name"] == extra["name"]:
            return existing
    schema = next(
        s
        for s in call(f"{base}/{resource}/schema", key=key)
        if s["implementation"] == implementation
        and (resource != "indexer" or s["name"] == "Generic Newznab")
    )
    for field in schema["fields"]:
        if field["name"] in fields:
            field["value"] = fields.pop(field["name"])
    assert not fields, f"champs absents du schéma {implementation} : {list(fields)}"
    return call(f"{base}/{resource}", {**schema, **extra}, key=key)


def configure() -> dict:
    urls = {
        "prowlarr": "http://127.0.0.1:19696/api/v1",
        "sonarr": "http://127.0.0.1:18989/api/v3",
        "radarr": "http://127.0.0.1:17878/api/v3",
    }
    keys = {name: api_key(name) for name in urls}
    for name, base in urls.items():
        wait(f"API {name}", lambda b=base, k=keys[name]: call(f"{b}/system/status", key=k))

    rdt = "http://127.0.0.1:16500/Api"
    wait("RDT", lambda: call("http://127.0.0.1:16500/api?mode=version"))
    try:
        call(f"{rdt}/Authentication/Create", RDT)
    except RuntimeError:
        call(f"{rdt}/Authentication/Login", RDT)
    # Sans ces catégories, le test du client SABnzbd échoue dans les Arr.
    call(f"{rdt}/Settings", [{"key": "General:Categories", "value": "sonarr,radarr"}], method="PUT")
    print("ok   RDT Client : compte et catégories créés")

    for app, category, field in (
        ("sonarr", "sonarr", "tvCategory"),
        ("radarr", "radarr", "movieCategory"),
    ):
        from_schema(
            urls[app],
            keys[app],
            "downloadclient",
            "Sabnzbd",
            {
                "host": "rdtclient",
                "port": 6500,
                "username": RDT["userName"],
                "password": RDT["password"],
                field: category,
            },
            name="RDT Client",
            enable=True,
        )
        print(f"ok   {app} : client SABnzbd vers RDT (test de connexion passé)")

    from_schema(
        urls["prowlarr"],
        keys["prowlarr"],
        "indexer",
        "Newznab",
        {"baseUrl": "http://ddl-bridge:8787", "apiPath": "/api", "apiKey": "lab-newznab-key"},
        name="DDL Bridge",
        enable=True,
        appProfileId=1,
        priority=25,
    )
    print("ok   Prowlarr : indexeur Generic Newznab (test passé)")
    for app, implementation, port in (("sonarr", "Sonarr", 8989), ("radarr", "Radarr", 7878)):
        from_schema(
            urls["prowlarr"],
            keys["prowlarr"],
            "applications",
            implementation,
            {
                "prowlarrUrl": "http://prowlarr:9696",
                "baseUrl": f"http://{app}:{port}",
                "apiKey": keys[app],
            },
            name=implementation,
            syncLevel="fullSync",
        )
    call(f"{urls['prowlarr']}/command", {"name": "ApplicationIndexerSync"}, key=keys["prowlarr"])
    for app in ("sonarr", "radarr"):
        indexers = wait(
            f"synchronisation vers {app}",
            lambda a=app: call(f"{urls[a]}/indexer", key=keys[a]),
        )
        if not any("DDL Bridge" in i["name"] for i in indexers):
            fail([f"{app} : l'indexeur du bridge n'est pas synchronisé"])
        print(f"ok   {app} : indexeur synchronisé « {indexers[0]['name']} »")
    return {name: (urls[name], keys[name]) for name in urls}


def root_folder(app: str, base: str, key: str, path: str) -> None:
    compose("exec", "-T", app, "sh", "-c", f"mkdir -p {path} && chown 1000:1000 {path}")
    if not any(f["path"].rstrip("/") == path for f in call(f"{base}/rootfolder", key=key)):
        call(f"{base}/rootfolder", {"path": path}, key=key)


def releases(base: str, key: str, query: str) -> list[dict]:
    found = call(f"{base}/release?{query}", key=key, timeout=180)
    for item in found:
        verdict = "refusée : " + " | ".join(item["rejections"]) if item["rejected"] else "acceptée"
        print(f"     {item['title']} [{item['quality']['quality']['name']}] {verdict}")
    if not any(not item["rejected"] for item in found):
        fail(["aucune release acceptée par l'application"])
    return found


def accept_any_language(base: str, key: str) -> None:
    """Sintel est anglophone : un profil « Original » refuse les noms MULTi.VFF."""
    profile = call(f"{base}/qualityprofile/1", key=key)
    profile["language"] = {"id": -1, "name": "Any"}
    call(f"{base}/qualityprofile/1", profile, method="PUT", key=key)


def add_movie(base: str, key: str) -> int:
    root_folder("radarr", base, key, "/movies")
    accept_any_language(base, key)
    existing = call(f"{base}/movie?tmdbId=45745", key=key)
    if existing:
        return existing[0]["id"]
    movie = call(f"{base}/movie/lookup/imdb?imdbId=tt1727587", key=key)
    movie.update(
        qualityProfileId=1,
        rootFolderPath="/movies",
        monitored=True,
        minimumAvailability="released",
        addOptions={"searchForMovie": False},
    )
    return call(f"{base}/movie", movie, key=key)["id"]


def add_series(base: str, key: str) -> tuple[int, int]:
    root_folder("sonarr", base, key, "/tv")
    series = [s for s in call(f"{base}/series", key=key) if s["title"] == "Pioneer One"]
    if not series:
        found = call(f"{base}/series/lookup?term=Pioneer+One", key=key)
        show = next(s for s in found if s["title"] == "Pioneer One")
        show.update(
            qualityProfileId=1,
            rootFolderPath="/tv",
            monitored=True,
            seasonFolder=True,
            addOptions={"searchForMissingEpisodes": False, "monitor": "all"},
        )
        series = [call(f"{base}/series", show, key=key)]
    identifier = series[0]["id"]
    episode = wait(
        "épisodes de la série",
        lambda: [
            e
            for e in call(f"{base}/episode?seriesId={identifier}", key=key)
            if e["seasonNumber"] == 1 and e["episodeNumber"] == 1
        ],
    )[0]
    call(
        f"{base}/episode/monitor",
        {"episodeIds": [episode["id"]], "monitored": True},
        method="PUT",
        key=key,
    )
    return identifier, episode["id"]


def rdt_tasks() -> list[dict]:
    """Détail de chaque tâche : la liste de RDT n'inclut pas les téléchargements."""
    base = "http://127.0.0.1:16500/Api/Torrents"
    return [call(f"{base}/Get/{task['torrentId']}") for task in call(base)]


def bridge_diagnostics() -> dict:
    return call(f"{BRIDGE}/diagnostics.json", key=ADMIN_KEY)


def task_problems(tasks: list[dict]) -> list[str]:
    problems = []
    if len(tasks) != len(EXPECTED):
        problems.append(f"{len(tasks)} tâche(s) RDT au lieu de {len(EXPECTED)}")
    categories = sorted(str(t.get("category")) for t in tasks)
    if categories != sorted(EXPECTED):
        problems.append(f"catégories {categories} au lieu de {sorted(EXPECTED)}")
    posts = [str(t.get("postUrl")) for t in tasks]
    if len(set(posts)) != len(posts):
        problems.append("deux tâches partagent une même URL de release")
    for task in tasks:
        label = task.get("category")
        wanted = EXPECTED.get(str(label), "?")
        if task.get("type") not in (2, "Ddl"):
            problems.append(f"{label} : la tâche n'est pas un téléchargement direct")
        if not re.fullmatch(
            r"http://ddl-bridge:8787/releases/[a-z0-9_-]+/[0-9a-f]{32}", str(task.get("postUrl"))
        ):
            problems.append(f"{label} : URL de release inattendue")
        if not str(task.get("rdName")).startswith(wanted):
            problems.append(f"{label} : release « {task.get('rdName')} » au lieu de « {wanted}… »")
        if task.get("error"):
            problems.append(f"{label} : tâche en erreur ({task['error']})")
        downloads = task.get("downloads") or []
        if not downloads:
            problems.append(f"{label} : aucun lien reçu")
        for download in downloads:
            path = str(download.get("path"))
            if not (path.startswith(DDL_HOSTER) and wanted in path):
                problems.append(f"{label} : lien qui n'est pas celui de la release")
            if download.get("error"):
                problems.append(f"{label} : téléchargement en erreur ({download['error']})")
    return problems


def delivery_problems(diagnostics: dict, logs: str) -> list[str]:
    problems = []
    deliveries = diagnostics.get("deliveries", [])
    states = [d.get("state") for d in deliveries]
    if states != ["submitted"] * len(EXPECTED):
        problems.append(f"états des remises : {states}")
    attempts = [d.get("post_attempts") for d in deliveries]
    if attempts != [1] * len(EXPECTED):
        problems.append(f"envois par remise : {attempts} au lieu d'un seul chacun")
    sent = logs.count("liens remis à RDT")
    if sent != len(EXPECTED):
        problems.append(f"{sent} envoi(s) de liens au lieu de {len(EXPECTED)}")
    for line in logs.splitlines():
        if " ERROR " in line or "Traceback" in line:
            problems.append(f"erreur dans le journal du bridge : {line[:160]}")
    return problems


def delivery_problems_now() -> list[str]:
    logs = compose("logs", "--no-log-prefix", "ddl-bridge")
    return delivery_problems(bridge_diagnostics(), logs)


def chain_problems() -> list[str]:
    logs = compose("logs", "--no-log-prefix", "ddl-bridge")
    return task_problems(rdt_tasks()) + delivery_problems(bridge_diagnostics(), logs)


def report() -> None:
    tasks = rdt_tasks()
    for task in tasks:
        print(
            f"     tâche RDT type={task.get('type')} catégorie={task.get('category')} "
            f"postUrl={task.get('postUrl')} liens={len(task.get('downloads') or [])} "
            f"statut={task.get('statusText')} erreur={task.get('error')}"
        )
    problems = chain_problems()
    if problems:
        fail(problems)
    print("ok   chaîne : deux tâches DDL identifiées et alimentées, une remise chacune")


def chain(apps: dict) -> None:
    base, key = apps["radarr"]
    movie = add_movie(base, key)
    print("ok   radarr : film ajouté, recherche interactive :")
    releases(base, key, f"movieId={movie}")
    call(f"{base}/command", {"name": "MoviesSearch", "movieIds": [movie]}, key=key)

    base, key = apps["sonarr"]
    _, episode = add_series(base, key)
    print("ok   sonarr : série ajoutée, recherche interactive :")
    releases(base, key, f"episodeId={episode}")
    call(f"{base}/command", {"name": "EpisodeSearch", "episodeIds": [episode]}, key=key)

    wait("deux tâches DDL dans RDT", lambda: len(rdt_tasks()) >= len(EXPECTED), 120)
    wait("remise des liens", lambda: not delivery_problems_now(), 120)
    time.sleep(30)  # une seconde remise ou une erreur tardive doit se voir
    report()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


direct = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def fetch(url: str, method: str, headers: dict) -> tuple[int, dict, bytes]:
    """Suit les redirections en ramenant chaque saut sur un port publié."""
    for _ in range(4):
        for internal, published in PUBLISHED.items():
            url = url.replace(internal, published, 1) if url.startswith(internal) else url
        request = urllib.request.Request(url, method=method, headers=headers)
        try:
            with direct.open(request, timeout=30) as response:
                return response.status, dict(response.headers), response.read(4096)
        except urllib.error.HTTPError as error:
            location = error.headers.get("Location")
            if error.code in (301, 302, 303, 307, 308) and location:
                url = urllib.parse.urljoin(url, location)
                continue
            return error.code, dict(error.headers), b""
    return 0, {}, b""


def playback_problems(url: str) -> list[str]:
    """HEAD, puis GET Range : un lecteur doit obtenir 206 et un début de MP4."""
    try:
        head, headers, _ = fetch(url, "HEAD", {})
        length = next((v for k, v in headers.items() if k.lower() == "content-length"), "0")
        status, headers, body = fetch(url, "GET", {"Range": "bytes=0-99"})
    except (OSError, ValueError) as error:
        return [f"média injoignable ({type(error).__name__})"]
    problems = []
    if head != 200 or not length.isdigit() or int(length) == 0:
        problems.append(f"HEAD : HTTP {head}, taille {length}")
    content_range = next((v for k, v in headers.items() if k.lower() == "content-range"), "")
    if status != 206:
        problems.append(f"GET Range : HTTP {status} au lieu de 206")
    elif not re.fullmatch(rf"bytes 0-99/{length}", content_range) or len(body) != 100:
        problems.append(f"GET Range incohérent ({content_range!r}, {len(body)} octets)")
    elif body[4:8] != b"ftyp":
        problems.append("le contenu lu n'est pas un MP4")
    return problems


def aiostreams_streams(proxied: bool = False) -> str:
    """Branche le bridge dans AIOStreams et rend la base des URL de flux ;
    ``proxied`` : avec le proxy intégré d'AIOStreams."""
    base = "http://127.0.0.1:13000"
    wait("AIOStreams", lambda: call(f"{base}/api/v1/status"))
    manifest = f"http://ddl-bridge:8787/{TOKEN}/manifest.json"
    config = {
        "presets": [
            {
                "type": "custom",
                "instanceId": "ddl",
                "enabled": True,
                "options": {
                    "name": "DDL Bridge",
                    "manifestUrl": manifest,
                    "timeout": 15000,
                    "resources": ["stream"],
                },
            }
        ],
        "formatter": {"id": "gdrive"},
        "sortCriteria": {"global": []},
    }
    if proxied:
        config["proxy"] = {
            "enabled": True,
            "id": "builtin",
            "credentials": PROXY_AUTH,
            "publicIp": "203.0.113.1",  # fictive : sans recherche d'adresse sortante
        }
    user = call(f"{base}/api/v1/user", {"config": config, "password": "lab-password"})["data"]
    return f"{base}/stremio/{user['uuid']}/{user['encryptedPassword']}/stream"


def aiostreams() -> None:
    base = aiostreams_streams()
    problems = []
    for content, expected in (
        ("movie/tt1727587", EXPECTED["radarr"]),
        ("series/tt1748166:1:1", EXPECTED["sonarr"]),
    ):
        streams = call(f"{base}/{content}.json")["streams"]
        print(f"     AIOStreams {content} : {len(streams)} flux")
        if not streams:
            problems.append(f"AIOStreams {content} : aucun flux")
        for stream in streams:
            url = stream.get("url") or ""
            filename = (stream.get("behaviorHints") or {}).get("filename")
            found = playback_problems(url) if url else [f"flux sans URL : {stream.get('name')!r}"]
            path_name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
            for named in (filename or "", path_name):
                if not named.startswith(expected):
                    found.append(f"fichier « {named} » au lieu de « {expected}… »")
            problems += [f"AIOStreams {content} : {problem}" for problem in found]
            if not found:
                print(f"ok   lecture {content} : HEAD 200 puis 206 ({url})")
    if problems:
        fail(problems)


def agent_problems(stream: dict, *, proxied: bool) -> list[str]:
    """Le flux à en-tête tel que le lecteur le reçoit, puis la lecture."""
    hints = stream.get("behaviorHints") or {}
    headers = (hints.get("proxyHeaders") or {}).get("request") or {}
    url = stream.get("url") or ""
    found = []
    if any(secret in json.dumps(stream) for secret in SECRETS):
        found.append("un secret figure dans le flux")
    if not (hints.get("filename") or "").startswith(AGENT_NAME):
        found.append(f"fichier « {hints.get('filename')} » au lieu de « {AGENT_NAME}… »")
    if proxied:
        # Le proxy envoie l'en-tête lui-même : le lecteur n'en a plus besoin.
        if not url.startswith("http://127.0.0.1:13000/api/v1/proxy/"):
            found.append("le flux ne passe pas par le proxy d'AIOStreams")
        headers = {}
    else:
        if url != AGENT_URL:
            found.append("l'adresse de la source a changé")
        if {k.lower(): v for k, v in headers.items()} != {k.lower(): v for k, v in AGENT.items()}:
            found.append(f"en-têtes annoncés : {sorted(headers)}")
        if hints.get("notWebReady") is not True:
            found.append("notWebReady absent")
        status, _, _ = fetch(url, "GET", {"Range": "bytes=0-99"})
        if status != 403:
            found.append(f"sans en-tête la source répond {status} : rien n'est prouvé")
    status, _, body = fetch(url, "GET", {**headers, "Range": "bytes=0-99"})
    if status != 206 or body[4:8] != b"ftyp":
        found.append(f"lecture refusée (HTTP {status})")
    return found


def headers() -> None:
    """Un en-tête sans secret suit jusqu'au lecteur, à travers AIOStreams ; un
    en-tête secret rend la source indisponible. Rien ne passe par le bridge."""
    problems = []
    cases = (
        ("bridge", f"{BRIDGE}/{TOKEN}/stream", False),
        ("AIOStreams", aiostreams_streams(), False),
        ("AIOStreams avec son proxy", aiostreams_streams(proxied=True), True),
    )
    for label, base, proxied in cases:
        streams = [s for s in call(f"{base}/{AGENT_CONTENT}.json")["streams"] if s.get("url")]
        if not streams:
            problems.append(f"{label} : aucun flux pour le média à en-tête")
        for stream in streams:
            found = agent_problems(stream, proxied=proxied)
            problems += [f"{label} : {problem}" for problem in found]
            if not found:
                print(f"ok   en-tête de lecture ({label}) : 206")
        private = [s for s in call(f"{base}/{PRIVATE_CONTENT}.json")["streams"] if s.get("url")]
        if private:
            problems.append(f"{label} : une source à en-tête secret est proposée")
    if problems:
        fail(problems)


def main(arguments: list[str]) -> None:
    steps = arguments or ["chain", "aiostreams", "headers"]
    unknown = [s for s in steps if s not in ("chain", "aiostreams", "headers")]
    if unknown:
        raise SystemExit(f"ÉCHEC : étape inconnue {unknown}")
    if "chain" in steps:
        chain(configure())
    if "aiostreams" in steps:
        aiostreams()
    if "headers" in steps:
        headers()


if __name__ == "__main__":
    main(sys.argv[1:])
