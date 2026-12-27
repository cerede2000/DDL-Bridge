"""Mode démonstration : catalogue d'œuvres libres, média servi par le serveur de
test et hébergeur fictif. Aucun secret tiers, aucune requête vers Internet.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

DEMO_HOSTER = "hoster.demo.invalid"


def catalog(media: str) -> dict:
    def hoster(name: str, ident: str) -> dict:
        return {"url": f"https://{DEMO_HOSTER}/{ident}/{name}.mkv", "package": "hoster"}

    def direct(name: str) -> dict:
        return {"url": f"{media}/media/{name}.mp4", "package": "direct", "filename": f"{name}.mp4"}

    def entry(ident, name, title, imdb, links, **extra):
        return {
            "id": ident,
            "name": name,
            "title": title,
            "imdb_id": imdb,
            "links": links,
            "size": "1.2 GB",
            "published": "2026-12-01T12:00:00+00:00",
            **extra,
        }

    sintel = "Sintel.2010.MULTi.VFF.1080p.WEB-DL.x264-DEMO"
    bunny = "Big.Buck.Bunny.2008.FRENCH.720p.WEB-DL.x264-DEMO"
    pilot = "Pioneer.One.S01E01.MULTi.VFF.720p.WEB-DL.x264-DEMO"
    second = "Pioneer.One.S01E02.MULTi.VFF.720p.WEB-DL.x264-DEMO"
    locked = "Elephants.Dream.2006.FRENCH.480p.DVDRip-DEMO"
    return {
        "version": 1,
        "releases": [
            entry(
                "sintel-1080",
                sintel,
                "Sintel",
                "tt1727587",
                [hoster(sintel, "a1"), direct(sintel)],
                tmdb_id=45745,
            ),
            # Premier candidat protégé : le miroir libre doit être retenu.
            entry(
                "bunny-720",
                bunny,
                "Big Buck Bunny",
                "tt1254207",
                [
                    {"url": f"{media}/protected/bunny", "package": "protege"},
                    hoster(bunny, "b1"),
                    direct(bunny),
                ],
                tmdb_id=10378,
            ),
            entry(
                "pioneer-s01e01",
                pilot,
                "Pioneer One",
                "tt1748166",
                [hoster(pilot, "c1"), direct(pilot)],
            ),
            entry(
                "pioneer-s01e02",
                second,
                "Pioneer One",
                "tt1748166",
                [hoster(second, "c2"), direct(second)],
            ),
            # Aucun miroir libre : exclue des deux sorties.
            entry(
                "elephants-480",
                locked,
                "Elephants Dream",
                "tt0807840",
                [{"url": f"{media}/protected/elephants", "package": "protege"}],
            ),
        ],
    }


def demo_provider(data_dir: Path, media_url: str) -> dict:
    path = data_dir / "demo_catalog.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(catalog(media_url.rstrip("/")), indent=2), encoding="utf-8")
    host = urlsplit(media_url).hostname or ""
    return {
        "id": "demo",
        "type": "json_catalog",
        "enabled": True,
        "private_hosts": [host],
        "config": {"path": str(path)},
    }
