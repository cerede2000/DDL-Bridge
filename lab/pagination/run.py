"""Pagination vue par de vrais Prowlarr, Sonarr et Radarr.

    python3 lab/pagination/run.py <image> <scénario> [sortie.json]

Le banc est détruit puis recréé : Prowlarr garde les capacités sept jours.
``LAB_HTTP_PROXY`` sert aux Arr pour leurs métadonnées.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import setup  # noqa: E402  (les appels d'API du banc principal)

setup.COMPOSE = ["docker", "compose", "-f", str(HERE / "compose.yaml")]
PROVIDER = {"type": "synthetique", "enabled": True, "trusted": True}

# Publications par source : films de Sintel, et éditions par épisode (10 épisodes).
SCENARIOS = {
    "sain": {
        "rapide": {"films": 80, "episodes": 10, "par_episode": 8, "delai_ms": 150},
        "lente": {
            "films": 60,
            "episodes": 10,
            "par_episode": 4,
            "delai_ms": 700,
            "qualite": "720p",
        },
    },
    "bloquees": {
        "bloquee-a": {
            "films": 12,
            "par_episode": 2,
            "episodes": 10,
            "bloquee": True,
            "qualite": "2160p",
        },
        "bloquee-b": {
            "films": 12,
            "par_episode": 2,
            "episodes": 10,
            "bloquee": True,
            "qualite": "2160p",
        },
        "bloquee-c": {
            "films": 12,
            "par_episode": 2,
            "episodes": 10,
            "bloquee": True,
            "qualite": "2160p",
        },
        "saine": {"films": 60, "episodes": 10, "par_episode": 6, "delai_ms": 300},
    },
    "mortes": {
        "trouee": {"films": 150, "episodes": 10, "par_episode": 12, "delai_ms": 100, "mortes": 4},
    },
}


def expected(plan: dict) -> dict:
    """Publications réellement disponibles (sources répondant, versions vivantes)."""
    films = season = episode = 0
    for config in plan.values():
        if config.get("bloquee"):
            continue
        dead = config.get("mortes", 0)
        alive = lambda n, d=dead: sum(1 for i in range(n) if not d or i % d)  # noqa: E731
        films += alive(config.get("films", 0))
        season += alive(config.get("par_episode", 0)) * config.get("episodes", 0)
        episode += alive(config.get("par_episode", 0))
    return {"film": films, "saison": season, "episode": episode}


def pages() -> list[dict]:
    logs = setup.compose("logs", "--no-log-prefix", "recorder")
    return [json.loads(line) for line in logs.splitlines() if line.startswith("{")]


def measure(label: str, action) -> dict:
    before = len(pages())
    started = time.monotonic()
    found = action()
    time.sleep(3)  # la dernière page a fini d'être notée
    result = {
        "recherche": label,
        "recus": len({r["guid"] for r in found}),
        "duree_s": round(time.monotonic() - started - 3, 1),
        "pages": pages()[before:],
    }
    print(json.dumps({k: v for k, v in result.items() if k != "pages"}, ensure_ascii=False))
    for page in result["pages"]:
        print("     ", json.dumps(page, ensure_ascii=False))
    return result


def configure() -> dict:
    urls = {
        "prowlarr": "http://127.0.0.1:19696/api/v1",
        "sonarr": "http://127.0.0.1:18989/api/v3",
        "radarr": "http://127.0.0.1:17878/api/v3",
    }
    keys = {name: setup.api_key(name) for name in urls}
    for name, base in urls.items():
        setup.wait(
            f"API {name}", lambda b=base, k=keys[name]: setup.call(f"{b}/system/status", key=k)
        )
    indexer = setup.from_schema(
        urls["prowlarr"],
        keys["prowlarr"],
        "indexer",
        "Newznab",
        {"baseUrl": "http://recorder:9000", "apiPath": "/api", "apiKey": "lab-newznab-key"},
        name="DDL Bridge",
        enable=True,
        appProfileId=1,
        priority=25,
    )
    for app, implementation, port in (("sonarr", "Sonarr", 8989), ("radarr", "Radarr", 7878)):
        setup.from_schema(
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
    setup.call(
        f"{urls['prowlarr']}/command", {"name": "ApplicationIndexerSync"}, key=keys["prowlarr"]
    )
    for app in ("sonarr", "radarr"):
        setup.wait(
            f"synchronisation vers {app}",
            lambda a=app: setup.call(f"{urls[a]}/indexer", key=keys[a]),
        )
    return {name: (urls[name], keys[name]) for name in urls} | {"indexer": indexer["id"]}


def versions() -> dict:
    found = {}
    for name, url in (
        ("prowlarr", "http://127.0.0.1:19696/api/v1"),
        ("sonarr", "http://127.0.0.1:18989/api/v3"),
        ("radarr", "http://127.0.0.1:17878/api/v3"),
    ):
        key = setup.api_key(name)
        found[name] = setup.call(f"{url}/system/status", key=key)["version"]
    found["ddl-bridge"] = json.loads(
        setup.compose(
            "exec",
            "-T",
            "ddl-bridge",
            "python",
            "-c",
            "import json,ddl_bridge;print(json.dumps(ddl_bridge.__version__))",
        )
    )
    return found


def run(plan: dict) -> dict:
    apps = configure()
    output = {"versions": versions(), "attendu": expected(plan), "mesures": []}
    print(json.dumps(output["versions"]), json.dumps(output["attendu"]))
    radarr, radarr_key = apps["radarr"]
    sonarr, sonarr_key = apps["sonarr"]
    movie = setup.add_movie(radarr, radarr_key)
    series, episode = setup.add_series(sonarr, sonarr_key)

    def releases(base: str, key: str, query: str) -> list[dict]:
        return setup.call(f"{base}/release?{query}", key=key, timeout=900)

    output["mesures"].append(
        measure("film (Radarr)", lambda: releases(radarr, radarr_key, f"movieId={movie}"))
    )
    output["mesures"].append(
        measure(
            "saison (Sonarr)",
            lambda: releases(sonarr, sonarr_key, f"seriesId={series}&seasonNumber=1"),
        )
    )
    output["mesures"].append(
        measure("épisode (Sonarr)", lambda: releases(sonarr, sonarr_key, f"episodeId={episode}"))
    )
    prowlarr, prowlarr_key = apps["prowlarr"]
    for offset in (0, 100):
        query = urllib.parse.urlencode(
            {
                "query": "Sintel",
                "type": "search",
                "limit": 100,
                "offset": offset,
                "indexerIds": apps["indexer"],
            }
        )
        output["mesures"].append(
            measure(
                f"interface Prowlarr, offset {offset}",
                lambda q=query: setup.call(f"{prowlarr}/search?{q}", key=prowlarr_key, timeout=300),
            )
        )
    logs = setup.compose("logs", "--no-log-prefix", "ddl-bridge")
    output["erreurs_bridge"] = [
        line[:200] for line in logs.splitlines() if " ERROR " in line or "Traceback" in line
    ]
    return output


def main(arguments: list[str]) -> None:
    image, scenario = arguments[0], arguments[1]
    plan = SCENARIOS[scenario]
    with tempfile.TemporaryDirectory() as temporary:
        config = Path(temporary) / "config"
        shutil.copytree(HERE / "config", config)
        providers = [{"id": name, **PROVIDER, "config": options} for name, options in plan.items()]
        (config / "providers.yaml").write_text(json.dumps({"providers": providers}))
        for path in (Path(temporary), config, *config.rglob("*")):
            path.chmod(0o755 if path.is_dir() else 0o644)
        os.environ |= {"DDL_BRIDGE_IMAGE": image, "PAGINATION_CONFIG": str(config)}
        setup.compose("down", "-v", "--remove-orphans")
        setup.compose("up", "-d")
        try:
            output = {"image": image, "scenario": scenario} | run(plan)
        finally:
            setup.compose("down", "-v", "--remove-orphans")
    if len(arguments) > 2:
        Path(arguments[2]).write_text(json.dumps(output, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
