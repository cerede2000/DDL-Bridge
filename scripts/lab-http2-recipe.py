"""Recette Newznab sans grab. À exécuter dans le conteneur du bridge."""

from __future__ import annotations

import json
import re
import sys
import time
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from defusedxml.ElementTree import fromstring

from ddl_bridge.config import load_settings

NS = "{http://www.newznab.com/DTD/2010/feeds/attributes/}"


def main():
    if len(sys.argv) != 4:
        raise SystemExit("usage : script TITRE_FILM_AUTORISE TITRE_SERIE_AUTORISE SAISON")
    film, series, season = sys.argv[1:]
    if not film.strip() or not series.strip() or not season.isdecimal():
        raise SystemExit("titres et saison requis")
    settings = load_settings()
    base = f"http://127.0.0.1:{settings.port}"
    key = (
        settings.newznab_api_key
        or (settings.data_dir / "secrets" / "newznab_api_key").read_text().strip()
    )
    admin = (
        settings.admin_api_key
        or (settings.data_dir / "secrets" / "admin_api_key").read_text().strip()
    )
    http = build_opener(ProxyHandler({}))
    seen = {}
    all_valid = True
    for label, params in [
        ("Film", {"t": "movie", "q": film}),
        ("Saison", {"t": "tvsearch", "q": series, "season": season}),
        ("Episode 3", {"t": "tvsearch", "q": series, "season": season, "ep": "3"}),
        ("Episode 03", {"t": "tvsearch", "q": series, "season": season, "ep": "03"}),
    ]:
        started = time.monotonic()
        query = urlencode({**params, "apikey": key, "limit": 50})
        with http.open(base + "/api?" + query, timeout=110) as response:
            root = fromstring(response.read(4 * 1024 * 1024))
            next_offset = response.headers.get("X-DDL-Next-Offset")
            request_id = response.headers.get("X-DDL-Request-ID")
            qualification = response.headers.get("X-DDL-Qualification-Status")
            partial = response.headers.get("X-DDL-Search-Partial")
            exact = response.headers.get("X-DDL-Total-Exact")
        if root.tag != "rss":
            raise SystemExit(f"Newznab erreur {root.get('code', '?')}")
        items = root.findall("channel/item")
        movix = {}
        for item in items:
            attrs = {a.get("name"): a.get("value") for a in item.findall(f"{NS}attr")}
            if attrs.get("provider") != "movix":
                continue
            title = item.findtext("title", "")
            years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", title)
            guid = item.findtext("guid", "")
            movix[guid] = {
                "title": title,
                "resolution": attrs.get("resolution"),
                "langues": attrs.get("languages"),
                "annee_dans_titre": years if label == "Film" else [],
                "saison": attrs.get("season"),
                "episode": attrs.get("episode"),
                "taille_octets": attrs.get("size"),
                "source": attrs.get("source"),
                "video": attrs.get("video_codec"),
                "audio": attrs.get("audio_codec"),
                "hdr": attrs.get("hdr"),
            }
        print(f"===== {label} ({time.monotonic() - started:.2f} s) =====")
        print(
            json.dumps(
                {
                    "resultats_page": len(items),
                    "movix_page": len(movix),
                    "qualification": qualification,
                    "partielle": partial,
                    "total_exact": exact,
                    "suivant": next_offset,
                    "metadonnees_movix": list(movix.values()),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        req = Request(base + "/diagnostics.json", headers={"X-API-Key": admin})  # noqa: S310 - URL de boucle locale constante
        with http.open(req, timeout=10) as response:
            diag = json.load(response)
        qual = diag.get("last_qualification", {}).get("newznab", {})
        if not request_id or request_id != qual.get("request_id"):
            print("Diagnostic concurrent : non corrélable")
            all_valid = False
        else:
            report = next(
                (r for r in qual.get("provider_reports", []) if r.get("provider") == "movix"), {}
            )
            state = next((p for p in diag["providers"] if p["id"] == "movix"), {})
            print(
                json.dumps(
                    {
                        "rapport_movix": report,
                        "verdicts_movix": qual.get("resolution_verdicts", {}).get("movix"),
                        "http2_demande": state.get("allow_http2"),
                        "derniere_reponse_http": state.get("last_http_response"),
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            if report.get("status") not in ("ok", "empty"):
                all_valid = False
        seen[label] = set(movix)
        if not movix or partial == "true" or exact != "true" or qualification != "complete":
            all_valid = False
            print("Recette partielle ou absence de résultat Movix : non concluant.")
    equivalent = bool(seen["Episode 3"]) and seen["Episode 3"] == seen["Episode 03"]
    print("Episodes 3/03 : GUID identiques" if equivalent else "Episodes 3/03 : non démontré")
    print("Aucun NZB demandé, aucune tâche créée.")
    return 0 if all_valid and equivalent else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        # Exception urllib peut contenir l'URL avec la clé API.
        raise SystemExit(f"Recette interrompue ({type(exc).__name__})") from None
