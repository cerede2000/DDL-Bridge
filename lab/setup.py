"""Configure le banc par les API officielles et vérifie la chaîne réelle :
Prowlarr → Sonarr/Radarr → RDT Client (addfile) → remise des liens par le bridge,
puis AIOStreams pour la lecture. Bibliothèque standard uniquement.
"""

from __future__ import annotations

import http.cookiejar
import json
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
    return call("http://127.0.0.1:16500/Api/Torrents")


def report() -> None:
    for task in rdt_tasks():
        print(
            f"     tâche RDT type={task.get('type')} catégorie={task.get('category')} "
            f"postUrl={task.get('postUrl')} liens={len(task.get('downloads') or [])} "
            f"erreur={task.get('error')}"
        )
    logs = compose("logs", "--no-log-prefix", "ddl-bridge")
    for line in logs.splitlines():
        if "ddl_bridge.rdt" in line or "ERROR" in line:
            print("     journal :", line[:200])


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

    wait("deux tâches DDL dans RDT", lambda: len(rdt_tasks()) >= 2, 120)
    time.sleep(20)
    print("ok   RDT : état des tâches après remise")
    report()


def aiostreams() -> None:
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
    user = call(f"{base}/api/v1/user", {"config": config, "password": "lab-password"})["data"]
    for content in ("movie/tt1727587", "series/tt1748166:1:1"):
        streams = call(
            f"{base}/stremio/{user['uuid']}/{user['encryptedPassword']}/stream/{content}.json"
        )["streams"]
        urls = [s.get("url", "") for s in streams]
        ok = any("media:8080" in u or "ddl-bridge" in u for u in urls)
        print(f"{'ok  ' if ok else 'ÉCHEC'} AIOStreams {content} : {len(streams)} flux")
        for stream in streams[:4]:
            print(
                f"     {stream.get('name', '')!r} → {stream.get('url', stream.get('externalUrl'))}"
            )


if __name__ == "__main__":
    steps = sys.argv[1:] or ["chain", "aiostreams"]
    if "chain" in steps:
        chain(configure())
    if "aiostreams" in steps:
        aiostreams()
