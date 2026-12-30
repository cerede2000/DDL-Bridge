"""Les exemples « Stream seul » et « Download seul », chargés par le vrai registre
à côté d'une source mixte ancienne. Données synthétiques."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from conftest import catalog_provider

EXAMPLES = Path(__file__).parents[1] / "examples/providers"
NAME = "Film.Exemple.2025.FRENCH.1080p.WEB.x264-GRP"


def example(tmp_path, kind: str, entry: dict) -> dict:
    shutil.copytree(EXAMPLES / kind, tmp_path / "config" / "providers" / kind)
    path = tmp_path / f"{kind}.json"
    path.write_text(json.dumps({"releases": [entry]}), encoding="utf-8")
    return {
        "id": kind,
        "type": kind,
        "enabled": True,
        "trusted": True,
        "private_hosts": ["127.0.0.1"],
        "config": {"path": str(path)},
    }


def shipped(kind: str) -> dict:
    path = EXAMPLES / kind / "catalogue.exemple.json"
    return json.loads(path.read_text(encoding="utf-8"))["releases"][0]


async def test_each_output_only_asks_its_own_sources(bridge_factory, tmp_path, media):
    stream = {**shipped("example_stream"), "url": f"{media}/needs-agent/demo.mp4"}
    download = shipped("example_download")
    legacy = {
        "id": "ancien",
        "name": NAME.replace("1080p", "720p"),
        "imdb_id": "tt0000002",
        "links": [{"url": f"{media}/media/demo.mp4"}],
    }
    providers = [
        example(tmp_path, "example_stream", stream),
        example(tmp_path, "example_download", download),
        catalog_provider(tmp_path, [legacy]),
    ]
    bridge = await bridge_factory(providers, rdt_debrid_provider="alldebrid")
    assert not bridge.services.registry.errors

    found = await bridge.streams("tt0000002")
    assert {s["url"] for s in found} == {stream["url"], f"{media}/media/demo.mp4"}
    (direct,) = [s for s in found if s["url"] == stream["url"]]
    assert direct["behaviorHints"]["proxyHeaders"] == {"request": stream["headers"]}

    titles = await bridge.titles(t="movie", imdbid="tt0000002")
    # Le lien d'hébergeur seul : ni la source Stream, ni l'adresse directe 720p.
    assert len(titles) == 1 and "1080p" in titles[0]
