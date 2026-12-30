"""Métadonnées : TMDB, Wikidata et Cinemeta simulés, chacun isolé des autres."""

from __future__ import annotations

import asyncio
import json
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import start_server
from ddl_bridge.db.database import Database
from ddl_bridge.metadata import wikidata
from ddl_bridge.metadata.resolver import MetadataResolver, merge
from ddl_bridge.net.http import DomainLimiter, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.sdk import Media, MediaType

IMDB = "tt0113277"


def binding(kind: str, value: str, lang: str = "", item: str = "Q42") -> dict:
    cell = {"value": value, **({"xml:lang": lang} if lang else {})}
    return {"item": {"value": item}, "kind": {"value": kind}, "value": cell}


def heat_rows() -> list[dict]:
    """Forme d'une réponse SPARQL, données reconstituées pour l'essai."""
    return [
        binding("title", "Heat", "en"),
        binding("language", "en"),
        binding("label", "Heat", "en"),
        binding("label", "Heat", "fr"),
        binding("alias", "LOTR", "en"),
        binding("alias", "Heat : six ans après", "fr"),
        binding("date", "1995-12-15T00:00:00Z"),
        binding("date", "1996-02-21T00:00:00Z"),
        binding("imdb", IMDB),
        binding("tmdb_movie", "949"),
    ]


class Services:
    """Ce que répondent les trois services, et ce qu'ils ont reçu."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.agents: list[str] = []
        self.queries: list[str] = []
        self.status = {"tmdb": 200, "wikidata": 200, "cinemeta": 200}
        self.delay = {"tmdb": 0.0, "wikidata": 0.0, "cinemeta": 0.0}
        self.headers: dict[str, dict] = {}
        self.body: dict[str, object] = {
            "wikidata": {"results": {"bindings": heat_rows()}},
            "cinemeta": {"meta": {"name": "Heat", "year": "1995", "moviedb_id": 949}},
        }
        self.tmdb = {
            f"/find/{IMDB}": {"movie_results": [{"id": 949}]},
            "/movie/949": {
                "title": "Heat",
                "original_title": "Heat",
                "original_language": "en",
                "release_date": "1995-12-15",
                "translations": {
                    "translations": [
                        {"iso_639_1": "fr", "iso_3166_1": "FR", "data": {"title": "Heat FR"}}
                    ]
                },
            },
        }

    def handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                name = parts.path.split("/")[1]
                fake.calls.append(name)
                fake.agents.append(self.headers.get("User-Agent", ""))
                if name == "wikidata":
                    fake.queries.append(parse_qs(parts.query)["query"][0])
                time.sleep(fake.delay[name])
                status = fake.status[name]
                payload = fake.body.get(name, {})
                if name == "tmdb":
                    payload = fake.tmdb.get(parts.path[len("/tmdb") :], {})
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                for key, value in fake.headers.get(name, {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


@pytest.fixture
def world(tmp_path):
    fake = Services()
    server, url = start_server(fake.handler())
    other = url.replace("127.0.0.1", "localhost")
    db = Database(tmp_path / "meta.sqlite")
    made: list[MetadataResolver] = []

    def build(*, sources=("tmdb", "wikidata", "cinemeta"), **options) -> MetadataResolver:
        limiter = DomainLimiter()
        resolver = MetadataResolver(
            db,
            limiter,
            tmdb_url=f"{url}/tmdb",
            tmdb_api_key="cle" if "tmdb" in sources else "",
            # Un autre nom d'hôte : les pauses sont tenues par domaine.
            wikidata_url=f"{other}/wikidata" if "wikidata" in sources else "",
            cinemeta_url=f"{url}/cinemeta" if "cinemeta" in sources else "",
            wikidata_user_agent="ddl-bridge/essai",
            **options,
        )
        # Le résolveur refuse les adresses privées : l'essai les autorise.
        resolver.http = SafeHttp(
            HostPolicy(None, frozenset({"127.0.0.1", "localhost"})), limiter, timeout=5.0
        )
        made.append(resolver)
        return resolver

    yield fake, build, db
    server.shutdown()
    server.server_close()


async def movie(resolver: MetadataResolver) -> Media:
    return await resolver.resolve(MediaType.MOVIE, IMDB, None)


def lifetime(db: Database) -> float:
    row = db.fetchone("SELECT expires_at FROM kv WHERE key LIKE 'meta:%'")
    return row["expires_at"] - time.time() if row else 0.0


async def test_tmdb_is_enough_when_it_knows_everything(world):
    fake, build, _ = world
    media = await movie(build())
    assert media.localized["fr-FR"] == "Heat FR" and media.provenance == "tmdb"
    assert set(fake.calls) == {"tmdb"}


async def test_wikidata_gives_titles_without_any_key(world):
    fake, build, _ = world
    media = await movie(build(sources=("wikidata", "cinemeta")))
    assert media.title == "Heat" and media.original_title == "Heat"
    assert media.original_language == "en" and media.year == 1995 and media.tmdb_id == 949
    # « fr » sans région : valable pour une demande en français, rien d'inventé.
    assert media.localized == {"fr": "Heat", "en": "Heat"}
    assert media.localized_title("fr-FR") == "Heat"
    assert "LOTR" not in media.titles and "Heat : six ans après" in media.titles
    # Deux années de sortie chez Wikidata : Cinemeta est consulté pour trancher.
    assert fake.calls == ["wikidata", "cinemeta"]
    assert fake.agents[0] == "ddl-bridge/essai"
    assert f'wdt:P345 "{IMDB}"' in fake.queries[0]


@pytest.mark.parametrize("failure", [500, 429, b"<html>pas du JSON"])
async def test_a_failing_tmdb_does_not_prevent_the_others(world, failure):
    fake, build, db = world
    if isinstance(failure, int):
        fake.status["tmdb"] = failure
    else:
        fake.tmdb[f"/find/{IMDB}"] = failure
    resolver = build()
    media = await movie(resolver)
    assert media.title == "Heat" and media.provenance.startswith("wikidata")
    assert "tmdb" in resolver.status()["last_failures"]
    assert 0 < lifetime(db) <= 300  # réponse amputée : gardée peu de temps


async def test_cinemeta_takes_over_when_the_two_others_fail(world):
    fake, build, _ = world
    fake.status.update(tmdb=500, wikidata=503)
    media = await movie(build())
    assert media.provenance == "cinemeta" and media.year == 1995


async def test_nothing_is_kept_when_every_source_fails(world):
    fake, build, db = world
    fake.status.update(tmdb=500, wikidata=500, cinemeta=500)
    resolver = build()
    media = await movie(resolver)
    assert media.title is None and media.imdb_id == IMDB
    assert lifetime(db) == 0
    fake.status.update(tmdb=200, wikidata=200, cinemeta=200)
    assert (await movie(resolver)).title  # réessayé, pas « sans métadonnées »


async def test_a_complete_answer_is_cached_for_its_whole_life(world):
    fake, build, db = world
    resolver = build(ttl=3600)
    await movie(resolver)
    calls = len(fake.calls)
    await movie(resolver)
    assert len(fake.calls) == calls and lifetime(db) > 3000
    db.execute("UPDATE kv SET expires_at = 0 WHERE key LIKE 'meta:%'")
    await movie(resolver)
    assert len(fake.calls) > calls


async def test_retry_after_is_respected(world):
    fake, build, _ = world
    fake.status["wikidata"] = 429
    fake.headers["wikidata"] = {"Retry-After": "120"}
    resolver = build(sources=("wikidata",))
    await movie(resolver)
    await movie(resolver)
    assert fake.calls == ["wikidata"]  # l'hôte est laissé tranquille
    assert resolver.status()["last_failures"]["wikidata"] == "RateLimited"


async def test_simultaneous_requests_ask_once_and_one_may_leave(world):
    fake, build, _ = world
    fake.delay["wikidata"] = 0.2
    resolver = build(sources=("wikidata",))
    first = asyncio.create_task(movie(resolver))
    second = asyncio.create_task(movie(resolver))
    await asyncio.sleep(0.05)
    first.cancel()
    assert (await second).title == "Heat"
    assert fake.calls == ["wikidata"]


async def test_the_budget_bounds_a_slow_source(world):
    fake, build, db = world
    fake.delay["tmdb"] = 1.0
    started = time.monotonic()
    media = await movie(build(budget=0.3))
    assert time.monotonic() - started < 0.9
    assert media.title is None and lifetime(db) == 0


def test_a_contradictory_source_adds_nothing():
    mine = Media(type=MediaType.MOVIE, tmdb_id=1, title="A", provenance="tmdb")
    other = Media(type=MediaType.MOVIE, tmdb_id=2, title="B", year=2000, provenance="wikidata")
    assert merge(mine, other) == mine


def test_a_less_reliable_source_only_completes():
    mine = Media(
        type=MediaType.MOVIE,
        title="Heat",
        titles=("Heat",),
        year=1995,
        localized={"fr-FR": "Heat FR"},
        provenance="tmdb",
    )
    other = Media(
        type=MediaType.MOVIE,
        title="Autre",
        titles=("HEAT", "Alias"),
        year=1996,
        original_title="Heat",
        localized={"fr-FR": "Faux", "en": "Heat"},
        provenance="wikidata",
    )
    merged = merge(mine, other)
    assert (merged.title, merged.year, merged.original_title) == ("Heat", 1995, "Heat")
    assert merged.localized == {"fr-FR": "Heat FR", "en": "Heat"}
    assert merged.titles == ("Heat", "Alias") and merged.provenance == "tmdb+wikidata"


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [*heat_rows(), binding("label", "Homonyme", "en", item="Q99")],
        [binding("label", "Une série", "en"), binding("tmdb_series", "5")],
    ],
    ids=["absent", "ambigu", "autre type"],
)
def test_an_absent_ambiguous_or_wrong_kind_answer_is_refused(rows):
    media = Media(type=MediaType.MOVIE, imdb_id=IMDB)
    assert wikidata.interpret(media, {"results": {"bindings": rows}}) is None


def test_aliases_that_differ_only_by_accents_take_one_place():
    """Vu sur le vrai Wikidata : « A l'ombre… » et « À l'ombre… » prenaient deux
    des quatre places d'alias."""
    rows = [
        binding("label", "The Shawshank Redemption", "en"),
        binding("label", "Les Évadés", "fr"),
        binding("alias", "A l'ombre de Shawshank", "fr"),
        binding("alias", "À l'ombre de Shawshank", "fr"),
        binding("alias", "Les Evades", "fr"),
        binding("alias", "Rita Hayworth and Shawshank Redemption", "en"),
        binding("alias", "刑務所のリタ・ヘイワース", "en"),
        binding("imdb", IMDB),
    ]
    found = wikidata.interpret(
        Media(type=MediaType.MOVIE, imdb_id=IMDB), {"results": {"bindings": rows}}
    )
    assert found is not None
    assert found[0].titles == (
        "The Shawshank Redemption",
        "Les Évadés",
        "A l'ombre de Shawshank",
        "Rita Hayworth and Shawshank Redemption",
        "刑務所のリタ・ヘイワース",
    )


def test_several_original_titles_are_not_guessed():
    rows = [
        binding("language", "ja"),
        binding("title", "仮の題", "ja"),
        binding("title", "別の題", "ja"),
        binding("label", "English name", "en"),
        binding("article", "Nom français (film, 1997)", "fr"),
    ]
    media, _ = wikidata.interpret(
        Media(type=MediaType.MOVIE, imdb_id=IMDB), {"results": {"bindings": rows}}
    )
    assert media.original_title is None
    assert media.localized["fr"] == "Nom français"


@pytest.mark.parametrize("imdb", ['tt1" } UNION { ?s ?p ?o', "nm0000001", None])
def test_only_a_well_formed_identifier_enters_the_query(imdb):
    assert wikidata.build_query(Media(type=MediaType.MOVIE, imdb_id=imdb)) is None


def test_a_tmdb_identifier_is_enough():
    query = wikidata.build_query(Media(type=MediaType.SERIES, tmdb_id=42))
    assert query and 'wdt:P4983 "42"' in query


async def test_several_release_years_are_settled_by_cinemeta(world):
    fake, build, _ = world
    fake.body["cinemeta"] = {"meta": {"name": "Heat", "year": "1996", "moviedb_id": 949}}
    assert (await movie(build(sources=("wikidata", "cinemeta")))).year == 1996
    # Sans personne pour trancher, la première sortie connue reste.
    assert (await movie(build(sources=("wikidata",)))).year == 1995


@pytest.mark.parametrize("source", ["wikidata", "cinemeta"])
async def test_a_source_naming_another_work_is_ignored(world, source):
    fake, build, _ = world
    del fake.tmdb["/movie/949"]["translations"]
    fake.tmdb["/movie/949"]["release_date"] = ""  # TMDB incomplet : on complète
    fake.body["wikidata"] = {
        "results": {
            "bindings": [
                binding("label", "Autre œuvre", "fr"),
                binding("label", "Other work", "en"),
                binding("date", "2001-01-01T00:00:00Z"),
                binding("tmdb_movie", "1000"),
            ]
        }
    }
    fake.body["cinemeta"] = {"meta": {"name": "Other", "year": "2001", "moviedb_id": 1000}}
    media = await movie(build(sources=("tmdb", source)))
    assert media.tmdb_id == 949 and media.year is None and media.provenance == "tmdb"
    assert not [t for t in media.titles if "Other" in t or "Autre" in t]
