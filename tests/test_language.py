"""Langue des titres : réglage global, groupes, fournisseurs, métadonnées, replis.

TMDB et les sources sont des doubles locaux. Les titres reprennent ceux
d'œuvres réelles pour que les différences soient vérifiables à l'œil.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from conftest import catalog_provider, make_settings, start_server
from ddl_bridge.config import load_settings
from ddl_bridge.config_reload import snapshot
from ddl_bridge.language import normalize_language
from ddl_bridge.net.http import DomainLimiter, Exchange, SafeHttp
from ddl_bridge.net.safety import HostPolicy
from ddl_bridge.profiles import Profile
from ddl_bridge.providers.registry import ProviderRegistry
from ddl_bridge.sdk import Media, MediaType, SearchQuery, release_identity
from ddl_bridge.search.engine import _refused
from ddl_bridge.services import Services


def translation(language: str, region: str, title: str, key: str = "title") -> dict:
    return {"iso_639_1": language, "iso_3166_1": region, "data": {key: title}}


HANGOVER = {
    "id": 18785,
    "imdb": "tt1119646",
    "kind": "movie",
    "details": {
        "title": "Very Bad Trip",
        "original_title": "The Hangover",
        "original_language": "en",
        "release_date": "2009-06-02",
        "external_ids": {"imdb_id": "tt1119646"},
        "translations": {
            "translations": [
                translation("en", "US", ""),
                translation("fr", "FR", "Very Bad Trip"),
                translation("fr", "CA", "Lendemain de veille"),
                translation("de", "DE", "Hangover"),
            ]
        },
    },
}
HEIST = {
    "id": 71446,
    "imdb": "tt6468322",
    "kind": "tv",
    "details": {
        "name": "La casa de papel",
        "original_name": "La casa de papel",
        "original_language": "es",
        "first_air_date": "2017-05-02",
        "external_ids": {"imdb_id": "tt6468322"},
        "translations": {
            "translations": [
                translation("en", "US", "Money Heist", "name"),
                translation("fr", "FR", "La casa de papel", "name"),
                translation("es", "ES", "", "name"),
            ]
        },
    },
}
WORKS = (HANGOVER, HEIST)


class Tmdb(BaseHTTPRequestHandler):
    requests: list = []
    down = False

    def log_message(self, *args):
        pass

    def do_GET(self):
        parts = urlsplit(self.path)
        params = {k: v[0] for k, v in parse_qs(parts.query).items()}
        type(self).requests.append((parts.path, params.get("language")))
        payload, status = {}, 200
        if self.down:
            status = 503
        for work in WORKS:
            if parts.path == f"/find/{work['imdb']}":
                payload = {f"{work['kind']}_results": [{"id": work["id"]}]}
            if parts.path == f"/{work['kind']}/{work['id']}":
                payload = work["details"]
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def tmdb():
    Tmdb.requests, Tmdb.down = [], False
    server, url = start_server(Tmdb)
    yield url
    server.shutdown()
    server.server_close()


def local(services, url: str):
    """Le résolveur refuse les adresses privées : l'essai les autorise."""
    services.metadata.tmdb_url = url
    services.metadata.http = SafeHttp(HostPolicy(None, frozenset({"127.0.0.1"})))
    return services


PLUGIN = """
from pydantic import BaseModel, ConfigDict

from ddl_bridge.parsing.text import dotted, normalize_title
from ddl_bridge.sdk import MediaType, Provider, Release


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    published: str = ""  # le titre tel que la source le publie
    deny: str = ""


class TitleProvider(Provider):
    config_model = Config

    def __init__(self, context):
        super().__init__(context)
        self.queries = []

    async def search(self, query):
        self.queries.append(query)
        if self.config.deny:
            await self.http.get(self.config.deny)
            return []
        asked = query.search_title or (query.media.title if query.media else query.text)
        if normalize_title(asked) != normalize_title(self.config.published):
            return []
        title = self.config.published
        return [
            Release(
                ref="edition",
                name=f"{dotted(title)}.2009.VFF.1080p.WEB-DL",
                title=title,
                type=MediaType.MOVIE,
                year=2009,
            )
        ]

    async def get_links(self, release):
        return []
"""


def titles_provider(
    tmp_path, published: str, name: str = "source", aware: bool = True, **extra
) -> dict:
    kind = "titles_plugin" if aware else "legacy_plugin"
    target = tmp_path / "config" / "providers" / kind
    target.mkdir(parents=True, exist_ok=True)
    (target / "provider.py").write_text(PLUGIN, encoding="utf-8")
    manifest = {
        "sdk_version": "1.1" if aware else "1.0",
        "id": kind,
        "name": "Essai de titres",
        "version": "1.0.0",
        "entrypoint": "provider:TitleProvider",
        "capabilities": ["search", "search_titles"] if aware else ["search"],
        "domains": [],
    }
    (target / "manifest.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    config = {"published": published}
    if "deny" in extra:
        config["deny"] = extra.pop("deny")
    return {
        "id": name,
        "type": kind,
        "enabled": True,
        "trusted": True,
        "private_hosts": ["127.0.0.1"],
        "config": config,
        **extra,
    }


def asked(services, name: str = "source") -> list[str]:
    return [q.search_title for q in services.registry.get(name).provider.queries]


async def movie(services, imdb: str = "tt1119646", kind: MediaType = MediaType.MOVIE):
    media = await services.metadata.resolve(kind, imdb, None)
    return SearchQuery(media=media, media_type=kind)


@pytest.mark.parametrize(
    ("given", "expected"),
    [("fr-FR", "fr-FR"), ("fr_ca", "fr-CA"), (" EN-us ", "en-US"), ("en-GB", "en-GB")],
)
def test_languages_are_normalised(given, expected):
    assert normalize_language(given) == expected


@pytest.mark.parametrize("value", ["fr", "french", "fr-FRA", "fr-FR;q=1", ""])
def test_unclear_languages_are_refused(value):
    with pytest.raises(ValueError):
        normalize_language(value)


def test_environment_settings(tmp_path):
    assert load_settings({}).ddl_search_language == "fr-FR"
    assert load_settings({}).tmdb_language == ""
    env = {"DDL_SEARCH_LANGUAGE": "en_gb", "TMDB_LANGUAGE": "fr-ca"}
    settings = load_settings(env)
    assert (settings.ddl_search_language, settings.tmdb_language) == ("en-GB", "fr-CA")
    with pytest.raises(ValueError):
        load_settings({"DDL_SEARCH_LANGUAGE": "klingon"})


def effective(registry, name: str) -> tuple[str, str]:
    instance = registry.get(name)
    return instance.search_language, instance.language_origin


async def test_provider_overrides_group_overrides_global(tmp_path):
    entries = [
        titles_provider(tmp_path, "x", name="seul"),
        titles_provider(tmp_path, "x", name="membre"),
        titles_provider(tmp_path, "x", name="propre", search_language="en-GB"),
    ]
    document = {
        "providers": entries,
        "groups": {"quebec": {"providers": ["membre", "propre"], "search_language": "fr-CA"}},
    }
    path = tmp_path / "config" / "providers.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    services = Services(make_settings(tmp_path, demo=False, ddl_search_language="en-US"))
    try:
        registry = services.registry
        assert effective(registry, "seul") == ("en-US", "global")
        assert effective(registry, "membre") == ("fr-CA", "groupe quebec")
        assert effective(registry, "propre") == ("en-GB", "fournisseur")
        assert registry.errors == {}
    finally:
        await services.close()


async def test_conflicting_groups_are_refused_unless_overridden(tmp_path):
    entries = [
        titles_provider(tmp_path, "x", name="ambigu"),
        titles_provider(tmp_path, "x", name="tranche", search_language="en-US"),
        titles_provider(tmp_path, "x", name="accord"),
    ]
    document = {
        "providers": entries,
        "groups": {
            "a": {"providers": ["ambigu", "tranche", "accord"], "search_language": "fr-FR"},
            "b": {"providers": ["ambigu", "tranche"], "search_language": "fr-CA"},
            "c": {"providers": ["accord"], "search_language": "fr-FR"},
        },
    }
    path = tmp_path / "config" / "providers.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    services = Services(make_settings(tmp_path, demo=False))
    try:
        assert set(services.registry.instances) == {"tranche", "accord"}
        assert "ambiguë" in services.registry.errors["ambigu"]
        assert effective(services.registry, "accord") == ("fr-FR", "groupe a")
    finally:
        await services.close()


@pytest.mark.parametrize(
    ("group", "label"),
    [
        ({"providers": ["inconnu"], "search_language": "fr-FR"}, "groupe g"),
        ({"providers": ["source"], "search_language": "francais"}, "groupe g"),
        ({"providers": ["source"], "langue": "fr-FR"}, "groupe g"),
    ],
)
async def test_invalid_groups_are_reported(tmp_path, group, label):
    document = {"providers": [titles_provider(tmp_path, "x")], "groups": {"g": group}}
    path = tmp_path / "config" / "providers.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    services = Services(make_settings(tmp_path, demo=False))
    try:
        assert label in services.registry.errors
    finally:
        await services.close()


async def test_language_is_not_part_of_the_instance_identity(bridge_factory, tmp_path):
    first = await bridge_factory([titles_provider(tmp_path, "x")])
    second = await bridge_factory([titles_provider(tmp_path, "x", search_language="en-US")])
    before = first.services.registry.get("source")
    after = second.services.registry.get("source")
    assert before.fingerprint == after.fingerprint
    assert first.services.engine.fingerprint(Profile()) != second.services.engine.fingerprint(
        Profile()
    )


@pytest.mark.parametrize(
    ("language", "expected"),
    [("fr-FR", "Very Bad Trip"), ("fr-CA", "Lendemain de veille"), ("en-US", "The Hangover")],
)
async def test_each_language_searches_its_own_title_first(
    bridge_factory, tmp_path, tmdb, language, expected
):
    bridge = await bridge_factory(
        [titles_provider(tmp_path, expected, search_language=language)], tmdb_api_key="k"
    )
    services = local(bridge.services, tmdb)
    result = await services.engine.search(Profile(), await movie(services))
    assert asked(services) == [expected]  # trouvé : aucun repli
    [report] = result.reports
    assert (report.language, report.queries, report.status) == (language, [expected], "ok")
    query = services.registry.get("source").provider.queries[0]
    assert query.language == language
    # Le titre canonique donné aux Arr ne change pas avec la langue.
    assert query.media.title == "The Hangover"
    assert query.media.original_title == "The Hangover"


async def test_fallbacks_follow_the_documented_order(bridge_factory, tmp_path, tmdb):
    bridge = await bridge_factory(
        [titles_provider(tmp_path, "introuvable", search_language="fr-CA")], tmdb_api_key="k"
    )
    services = local(bridge.services, tmdb)
    result = await services.engine.search(Profile(), await movie(services))
    # Préféré, original (= anglais, une seule fois), puis même langue ailleurs.
    assert asked(services) == ["Lendemain de veille", "The Hangover", "Very Bad Trip"]
    assert result.reports[0].status == "empty"


async def test_series_falls_back_to_original_then_english(bridge_factory, tmp_path, tmdb):
    bridge = await bridge_factory(
        [titles_provider(tmp_path, "introuvable", search_language="fr-CA")], tmdb_api_key="k"
    )
    services = local(bridge.services, tmdb)
    media = await services.metadata.resolve(MediaType.SERIES, "tt6468322", None)
    assert media.localized_title("fr-CA") is None  # traduction absente
    await services.engine.search(
        Profile(), SearchQuery(media=media, media_type=MediaType.SERIES, season=1)
    )
    assert asked(services) == ["La casa de papel", "Money Heist"]


async def test_a_refusal_never_triggers_another_variant(bridge_factory, tmp_path, tmdb):
    denied, url = start_server(Forbidden)
    try:
        bridge = await bridge_factory(
            [titles_provider(tmp_path, "x", deny=f"{url}/")], tmdb_api_key="k"
        )
        services = local(bridge.services, tmdb)
        result = await services.engine.search(Profile(), await movie(services))
        assert asked(services) == ["Very Bad Trip"]
        assert result.reports[0].error_kind == "forbidden"
    finally:
        denied.shutdown()
        denied.server_close()


class Forbidden(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(403)
        self.send_header("Content-Length", "0")
        self.end_headers()


async def test_an_older_plugin_keeps_its_query(bridge_factory, tmp_path, tmdb):
    bridge = await bridge_factory(
        [titles_provider(tmp_path, "The Hangover", aware=False)], tmdb_api_key="k"
    )
    services = local(bridge.services, tmdb)
    result = await services.engine.search(Profile(), await movie(services))
    [query] = services.registry.get("source").provider.queries
    assert query.search_title is None and query.media.title == "The Hangover"
    assert result.reports[0].queries == []
    assert not services.registry.get("source").search_titles


async def test_the_cache_is_separate_for_each_language(bridge_factory, tmp_path, tmdb):
    bridge = await bridge_factory(
        [
            titles_provider(tmp_path, "Very Bad Trip", name="fr", search_language="fr-FR"),
            titles_provider(tmp_path, "Very Bad Trip", name="ca", search_language="fr-CA"),
        ],
        tmdb_api_key="k",
    )
    services = local(bridge.services, tmdb)
    query = await movie(services)
    await services.engine.search(Profile(), query)
    again = await services.engine.search(Profile(), query)
    assert again.cached
    assert asked(services, "fr") == ["Very Bad Trip"]
    assert asked(services, "ca") == ["Lendemain de veille", "The Hangover", "Very Bad Trip"]


async def test_the_same_edition_keeps_one_identity_across_languages(bridge_factory, tmp_path, tmdb):
    found = {}
    for language in ("fr-FR", "en-US"):
        bridge = await bridge_factory(
            [titles_provider(tmp_path, "Very Bad Trip", search_language=language)],
            tmdb_api_key="k",
        )
        services = local(bridge.services, tmdb)
        result = await services.engine.search(Profile(), await movie(services))
        [group] = result.groups
        found[language] = (group.primary.id, release_identity(group.primary.release))
        count = services.db.count("SELECT COUNT(*) FROM releases")
    assert found["fr-FR"] == found["en-US"]
    assert count == 1


async def test_tmdb_language_is_an_override(bridge_factory, tmp_path, tmdb):
    bridge = await bridge_factory(
        [titles_provider(tmp_path, "Lendemain de veille", search_language="fr-CA")],
        tmdb_api_key="k",
        ddl_search_language="fr-FR",
    )
    services = local(bridge.services, tmdb)
    await movie(services)
    assert Tmdb.requests[-1] == ("/movie/18785", "fr-FR")  # la langue globale

    Tmdb.requests.clear()
    other = await bridge_factory(
        [titles_provider(tmp_path, "Lendemain de veille", search_language="fr-CA")],
        tmdb_api_key="k",
        tmdb_language="en-US",
    )
    services = local(other.services, tmdb)
    result = await services.engine.search(Profile(), await movie(services))
    assert Tmdb.requests[-1] == ("/movie/18785", "en-US")  # clé de cache distincte
    # La préférence du fournisseur reste la sienne.
    assert asked(services) == ["Lendemain de veille"]
    assert len(result.groups) == 1


async def test_original_equal_to_english_is_searched_once():
    media = Media(
        type=MediaType.MOVIE,
        title="The Hangover",
        original_title="The Hangover",
        english_title="The Hangover",
        titles=("THE HANGOVER", "The Hangover!"),
    )
    assert media.titles_by_preference("en-US") == ("The Hangover",)


async def test_without_tmdb_the_search_still_works(bridge_factory, tmp_path):
    bridge = await bridge_factory([titles_provider(tmp_path, "The Hangover")])
    services = bridge.services
    media = Media(type=MediaType.MOVIE, imdb_id="tt1119646", title="The Hangover", year=2009)
    result = await services.engine.search(
        Profile(), SearchQuery(media=media, media_type=MediaType.MOVIE)
    )
    assert asked(services) == ["The Hangover"]
    assert len(result.groups) == 1


async def test_tmdb_failure_is_not_cached(bridge_factory, tmp_path, tmdb):
    bridge = await bridge_factory([titles_provider(tmp_path, "x")], tmdb_api_key="k")
    services = local(bridge.services, tmdb)
    Tmdb.down = True
    assert (await services.metadata.resolve(MediaType.MOVIE, "tt1119646", None)).title is None
    Tmdb.down = False
    media = await services.metadata.resolve(MediaType.MOVIE, "tt1119646", None)
    assert media.provenance == "tmdb"
    assert media.localized["fr-CA"] == "Lendemain de veille"


async def test_reload_applies_a_new_language(tmp_path, tmdb):
    path = tmp_path / "config" / "providers.yaml"
    entry = titles_provider(tmp_path, "Very Bad Trip")
    path.write_text(yaml.safe_dump({"providers": [entry]}), encoding="utf-8")
    settings = make_settings(tmp_path, demo=False, tmdb_api_key="k")
    services = local(Services(settings), tmdb)
    await services.registry.start()
    try:
        query = await movie(services)
        await services.engine.search(Profile(), query)
        identity = services.db.fetchone("SELECT id FROM releases")["id"]
        document = {
            "providers": [entry],
            "groups": {"ca": {"providers": ["source"], "search_language": "fr-CA"}},
        }
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        assert await services.reload_configuration(snapshot(settings.config_dir))
        assert effective(services.registry, "source") == ("fr-CA", "groupe ca")
        await services.engine.search(Profile(), query)
        assert asked(services)[0] == "Lendemain de veille"
        row = services.db.fetchone("SELECT superseded FROM releases WHERE id = ?", (identity,))
        assert not row["superseded"]  # changer de langue ne retire aucune édition

        # Une configuration ambiguë est refusée, l'ancienne reste.
        document["groups"]["fr"] = {"providers": ["source"], "search_language": "fr-FR"}
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        assert not await services.reload_configuration(snapshot(settings.config_dir))
        assert effective(services.registry, "source") == ("fr-CA", "groupe ca")
    finally:
        await services.close()


async def test_newznab_and_stremio_use_the_preference(bridge_factory, tmp_path, tmdb):
    bridge = await bridge_factory([titles_provider(tmp_path, "Very Bad Trip")], tmdb_api_key="k")
    services = local(bridge.services, tmdb)
    await bridge.newznab(t="movie", imdbid="tt1119646")
    assert asked(services)[0] == "Very Bad Trip"
    services.engine.cache.db.execute("DELETE FROM provider_cache")
    services.registry.get("source").provider.queries.clear()
    await bridge.streams("tt1119646")
    assert asked(services)[0] == "Very Bad Trip"


async def test_a_text_search_is_never_translated(bridge_factory, tmp_path, tmdb):
    bridge = await bridge_factory(
        [titles_provider(tmp_path, "x"), catalog_provider(tmp_path, [])], tmdb_api_key="k"
    )
    services = local(bridge.services, tmdb)
    await services.engine.search(Profile(), SearchQuery(text="Very Bad Trip"))
    assert asked(services) == ["Very Bad Trip"]
    assert Tmdb.requests == []


async def test_the_console_explains_languages_and_titles(bridge_factory, tmp_path, tmdb):
    bridge = await bridge_factory(
        [titles_provider(tmp_path, "Lendemain de veille", search_language="fr-CA")],
        tmdb_api_key="k",
    )
    local(bridge.services, tmdb)
    await bridge.client.post(
        "/admin/api/login", json={"key": "admin-key"}, headers={"origin": "http://bridge.test"}
    )
    session = (await bridge.client.get("/admin/api/session")).json()
    headers = {"x-csrf-token": session["csrf"], "origin": "http://bridge.test"}
    reply = await bridge.client.post(
        "/admin/api/search", json={"kind": "movie", "imdb": "tt1119646"}, headers=headers
    )
    report = reply.json()
    assert report["languages"] == {
        "search": "fr-FR",
        "tmdb": "fr-FR",
        "tmdb_override": False,
        "metadata_sources": ["tmdb"],
    }
    assert report["titles"]["canonical"] == "The Hangover"
    assert report["titles"]["localized"] == {"fr-CA": "Lendemain de veille"}
    assert report["titles"]["provenance"] == "tmdb"
    [source] = report["providers"]
    assert (source["language"], source["queries"]) == ("fr-CA", ["Lendemain de veille"])
    [card] = (await bridge.client.get("/admin/api/providers")).json()["providers"]
    assert (card["search_language"], card["language_origin"]) == ("fr-CA", "fournisseur")
    assert card["search_titles"]


@pytest.mark.parametrize(
    ("ranking", "order"), [("quality", ["2160p", "720p"]), ("neutral", ["720p", "2160p"])]
)
async def test_quality_ranking_can_be_turned_off(bridge_factory, tmp_path, ranking, order):
    entries = [
        {"id": name, "name": f"Film.Test.2026.VFF.{name}.WEB-DL", "links": [], "year": 2026}
        for name in ("720p", "2160p")
    ]
    bridge = await bridge_factory([catalog_provider(tmp_path, entries)])
    services = bridge.services
    query = SearchQuery(text="Film Test", media_type=MediaType.MOVIE)
    result = await services.engine.search(Profile(default_ranking=ranking), query)
    found = [g.primary.release.resolution for g in result.groups]
    if ranking == "quality":
        assert found == order
    else:
        # Ordre stable, sans égard à la qualité : celui des identifiants.
        ids = [g.primary.id for g in result.groups]
        assert ids == sorted(ids)


class Remote(BaseHTTPRequestHandler):
    bodies: list = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        type(self).bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        body = b'{"releases": []}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.mark.parametrize("opted", [False, True])
async def test_remote_service_receives_new_fields_only_on_request(
    bridge_factory, tmp_path, tmdb, opted
):
    Remote.bodies = []
    server, url = start_server(Remote)
    entry = {
        "id": "distant",
        "type": "remote_http",
        "enabled": True,
        "private_hosts": ["127.0.0.1"],
        "config": {"url": url, "search_titles": opted},
    }
    try:
        bridge = await bridge_factory([entry], tmdb_api_key="k")
        services = local(bridge.services, tmdb)
        await services.engine.search(Profile(), await movie(services))
    finally:
        server.shutdown()
        server.server_close()
    if opted:
        asked_for = [b["search_title"] for b in Remote.bodies]
        assert asked_for == ["Very Bad Trip", "The Hangover", "Lendemain de veille"]
        assert Remote.bodies[0]["language"] == "fr-FR"
    else:
        [body] = Remote.bodies
        assert set(body) == {"media", "media_type", "text", "season", "episode"}
        assert set(body["media"]) == {"type", "imdb_id", "tmdb_id", "title", "titles", "year"}


@pytest.mark.parametrize(
    ("statuses", "refused"),
    [
        ([], False),
        ([200, 200], False),
        ([502, 200], False),  # reprise réussie
        ([200, 503], True),
        ([403, 200], True),  # refus avalé par la source
        ([429], True),
    ],
)
def test_what_stops_the_title_fallbacks(statuses, refused):
    assert _refused([Exchange(status) for status in statuses]) is refused


async def test_older_plugins_keep_the_previous_title_list(bridge_factory, tmp_path, tmdb):
    bridge = await bridge_factory(
        [titles_provider(tmp_path, "The Hangover", aware=False)], tmdb_api_key="k"
    )
    services = local(bridge.services, tmdb)
    query = await movie(services)
    await services.engine.search(Profile(), query)
    [sent] = services.registry.get("source").provider.queries
    # Ni fr-CA ni en-GB en plus : ils restent dans ``localized``.
    assert "Lendemain de veille" not in sent.media.titles
    assert {"The Hangover", "Very Bad Trip"} <= set(sent.media.titles)
    assert sent.media.localized["fr-CA"] == "Lendemain de veille"


def source(registry_entry: dict, tmp_path):
    registry = ProviderRegistry(DomainLimiter(1))
    registry.load(tmp_path, [registry_entry])
    assert not registry.errors
    return registry.get(registry_entry["id"])


async def test_turning_rendering_on_keeps_the_releases(bridge_factory, tmp_path):
    entry = titles_provider(tmp_path, "Film")
    bridge = await bridge_factory([entry])
    services = bridge.services
    config_dir = services.settings.config_dir
    plain = source(entry, config_dir)
    rendered = source({**entry, "allow_render": True}, config_dir)
    other = source({**entry, "private_hosts": ["127.0.0.2"]}, config_dir)
    assert plain.fingerprint != rendered.fingerprint  # les caches, eux, sont séparés
    services._record_sources({"source": plain})
    assert not services._record_sources({"source": rendered})
    assert not services._record_sources({"source": plain})
    assert services._record_sources({"source": other}) == {"source"}


def test_title_fallbacks_of_a_remote_source_keep_its_releases(tmp_path):
    entry = {
        "id": "far",
        "type": "remote_http",
        "enabled": True,
        "config": {"url": "http://remote.example:8000"},
    }
    plain = source(entry, tmp_path)
    opted = source({**entry, "config": {**entry["config"], "search_titles": True}}, tmp_path)
    assert plain.source_fingerprint == plain.fingerprint == opted.source_fingerprint
    assert plain.fingerprint != opted.fingerprint
