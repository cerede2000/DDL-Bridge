"""La préqualification branchée dans le noyau, de la recherche à RDT et au Stream.

Données entièrement synthétiques : faux AllDebrid (``testing.debrid_server``),
faux RDT Client, et l'exemple ``examples/providers/example_debrid`` chargé par
le vrai registre.
"""

from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path

import pytest
import yaml

from ddl_bridge.__main__ import main
from ddl_bridge.admin.diagnose import DiagnosticRequest, diagnose
from ddl_bridge.sdk import DebridSource
from ddl_bridge.testing import debrid_server
from ddl_bridge.testing.debrid_server import KEY, File, State
from test_rdt import process

EXAMPLE = Path(__file__).parents[1] / "examples/providers/example_debrid"
PAGES = "https://pages.example.invalid"
ELSEWHERE = "https://hote-inconnu.invalid"
SERIES = "tt0000001"
FILM = "tt0000002"


class Debrid:
    def __init__(self) -> None:
        self.state = State()
        self.server = debrid_server.serve(self.state)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def calls(self, path: str) -> int:
        return sum(found == path for _, found, _ in self.state.calls)

    def redirectors(self) -> int:
        return self.calls("/v4/link/redirector")

    def infos(self) -> int:
        return self.calls("/v4/link/infos")

    def page(self, name: str, *files: tuple[str, int], host: str = "rapidgator.net") -> str:
        """Une page intermédiaire qui cache un lien d'hébergeur par fichier."""
        page = f"{PAGES}/{name}"
        links = []
        for filename, size in files:
            link = f"https://{host}/file/{name}/{filename}"
            self.state.files[link] = File(name=filename, size=size)
            links.append(link)
        self.state.pages[page] = links
        return page


@pytest.fixture
def debrid():
    fake = Debrid()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def mirror(url: str, kind: str = "redirector") -> dict:
    return {"url": url, "kind": kind}


def entry(ref: str, name: str, imdb: str, *mirrors: str) -> dict:
    return {"ref": ref, "name": name, "imdb_id": imdb, "mirrors": [mirror(u) for u in mirrors]}


def episode(number: int) -> str:
    return f"Serie.Exemple.2025.S01E{number:02d}.FRENCH.1080p.WEB.x264-GRP"


GOOD = (f"{episode(1)}.mkv", 3_000_000_000)


def plugin(tmp_path, releases, name="pages", *, verify=False, **instance) -> dict:
    target = tmp_path / "config" / "providers" / "example_debrid"
    if not target.exists():
        shutil.copytree(EXAMPLE, target)
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"releases": releases}), encoding="utf-8")
    return {
        "id": name,
        "type": "example_debrid",
        "enabled": True,
        "trusted": True,
        "allow_debrid_inspection": True,
        "debrid_inspection_hosts": ["pages.example.invalid"],
        "config": {"path": str(path), "verify_on_search": verify},
        **instance,
    }


def settings(debrid, rdt=None, **extra):
    values = {
        "demo": False,
        "debrid_inspection_enabled": True,
        "debrid_inspection_alldebrid_api_key": KEY,
        "alldebrid_api_url": debrid.url,
    }
    if rdt is None:
        values["rdt_debrid_provider"] = "alldebrid"  # le RDT de l'installation
        # Aucun RDT à interroger : le compte commun se déclare, jamais présumé.
        values["debrid_inspection_same_account_as_rdt"] = True
    else:
        values.update(
            rdt_link_delivery_enabled=True,
            rdt_base_url=rdt.url,
            rdt_username="bridge",
            rdt_password="secret-rdt",
        )
    return {**values, **extra}


@pytest.fixture
def build(bridge_factory, tmp_path, debrid):
    async def start(releases, *, rdt=None, verify=False, instance=None, **extra):
        conf = plugin(tmp_path, releases, verify=verify, **(instance or {}))
        return await bridge_factory([conf], **settings(debrid, rdt, **extra))

    return start


def one(debrid, *files) -> list[dict]:
    page = debrid.page("e1", *(files or (GOOD,)))
    return [entry("s01e01", episode(1), SERIES, page)]


async def search(bridge, **params):
    return await bridge.newznab(t="tvsearch", imdbid=SERIES, **{"season": 1, **params})


async def titles(bridge, **params) -> list[str]:
    return [i.findtext("title") for i in (await search(bridge, **params)).findall("channel/item")]


async def test_a_redirector_is_qualified_without_unlocking_anything(build, debrid):
    bridge = await build(one(debrid))
    (item,) = (await search(bridge)).findall("channel/item")
    assert item.findtext("title") == "Serie.Exemple.S01E01.FRENCH.1080p.WEB-DL.x264-GRP"
    assert (
        int(item.find("enclosure").get("length")) == GOOD[1]
    )  # taille du fichier, pas une estimation
    assert debrid.redirectors() == 1 and debrid.infos() == 1
    assert debrid.calls("/v4/link/unlock") == 0 and debrid.state.served == 0


async def test_the_virtual_link_reaches_rdt_once(build, debrid, rdt):
    bridge = await build(one(debrid), rdt=rdt)
    (item,) = (await search(bridge)).findall("channel/item")
    response = await bridge.nzb(item)
    assert response.status_code == 200
    content = response.content
    assert debrid.url.encode() not in content and b"rapidgator" not in content
    rdt.add_file(content, "sonarr")
    rdt.add_file(content, "sonarr")  # double remise de Sonarr : même tâche
    await process(bridge)
    await process(bridge)
    assert len(rdt.items) == 1 and len(rdt.link_posts) == 1
    posted = rdt.link_posts[0]["links"]  # une adresse par ligne
    assert posted.startswith(f"{debrid.url}/virtual/") and "\n" not in posted
    assert [i["category"] for i in rdt.items.values()] == ["sonarr"]
    assert debrid.calls("/v4/link/unlock") == 0

    dump = "\n".join(bridge.services.db._conn.iterdump())
    assert "/virtual/" not in dump and KEY not in dump


# Recette synthétique : 41 occurrences, 33 pages distinctes, 8 épisodes.
MIRRORS = {1: 5, **{number: 4 for number in range(2, 9)}}


def season(debrid) -> list[dict]:
    """Une seule page mène à un hébergeur pris en charge : le dernier miroir de
    l'épisode 1. Chaque épisode cite en plus une de ses pages une seconde fois."""
    releases = []
    for number, count in MIRRORS.items():
        pages = []
        for index in range(count):
            good = number == 1 and index == count - 1
            pages.append(
                debrid.page(
                    f"s01e{number:02d}-m{index}",
                    (f"{episode(number)}.mkv", GOOD[1]),
                    host="rapidgator.net" if good else "hote-inconnu.invalid",
                )
            )
        releases.append(entry(f"s01e{number:02d}", episode(number), SERIES, *pages, pages[0]))
    return releases


async def test_season_recipe_asks_each_page_once_and_keeps_the_only_good_one(build, debrid, rdt):
    releases = season(debrid)
    occurrences = sum(len(r["mirrors"]) for r in releases)
    distinct = {m["url"] for r in releases for m in r["mirrors"]}
    assert (len(releases), occurrences, len(distinct)) == (8, 41, 33)
    film = debrid.page("digger", ("Digger.2025.FRENCH.1080p.WEB.x264-GRP.mkv", 4_000_000_000))
    releases.append(entry("digger", "Digger.2025.FRENCH.1080p.WEB.x264-GRP", FILM, film))
    bridge = await build(releases, rdt=rdt)

    items = (await search(bridge)).findall("channel/item")
    assert [i.findtext("title") for i in items] == [
        "Serie.Exemple.S01E01.FRENCH.1080p.WEB-DL.x264-GRP"
    ]
    assert debrid.redirectors() == 33 and debrid.infos() == 33

    rdt.add_file((await bridge.nzb(items[0])).content, "sonarr")
    await process(bridge)
    assert len(rdt.items) == 1 and len(rdt.link_posts) == 1
    assert rdt.link_posts[0]["links"].count("/virtual/") == 1
    assert [i["category"] for i in rdt.items.values()] == ["sonarr"]  # le film n'est pas remis
    assert debrid.calls("/v4/link/unlock") == 0 and debrid.state.served == 0


async def test_unsupported_mirrors_give_a_complete_empty_answer(build, debrid):
    page = debrid.page("e1", GOOD, host="hote-inconnu.invalid")
    bridge = await build([entry("s01e01", episode(1), SERIES, page)])
    assert await titles(bridge) == []
    calls = debrid.redirectors()
    assert await titles(bridge) == [] and debrid.redirectors() == calls  # refus retenu
    status = bridge.services.inspection.status()
    assert status["state"] == "pret" and status["results"] == {"unsupported_host": 1}


async def test_a_direct_hoster_link_never_reaches_the_debrid_service(build, debrid):
    link = f"https://rapidgator.net/file/direct/{GOOD[0]}"
    release = entry("s01e01", episode(1), SERIES)
    release["mirrors"] = [mirror(link, "standard")]
    bridge = await build([release])
    assert len(await titles(bridge)) == 1
    assert debrid.redirectors() == 0 and debrid.infos() == 0


@pytest.mark.parametrize(
    "files",
    [
        ((f"{episode(2)}.mkv", GOOD[1]),),  # un autre épisode
        ((f"{episode(1)}.mkv", GOOD[1]), (f"{episode(1)}.REPACK.mkv", GOOD[1])),  # ambigu
        ((f"{episode(1)}.Sample.mkv", 40_000_000),),
    ],
    ids=["autre_episode", "lot_ambigu", "extrait"],
)
async def test_a_page_that_does_not_hold_the_edition_is_refused(build, debrid, files):
    bridge = await build(one(debrid, *files))
    assert await titles(bridge) == []
    assert debrid.infos() == 1


async def test_a_page_outside_the_declared_domains_is_never_asked(build, debrid):
    bridge = await build(one(debrid), instance={"debrid_inspection_hosts": ["autre.invalid"]})
    assert await titles(bridge) == []
    assert debrid.redirectors() == 0 and debrid.infos() == 0


@pytest.mark.parametrize(
    "change",
    [
        {"instance": {"allow_debrid_inspection": False}},
        {"debrid_inspection_enabled": False},
        {"debrid_inspection_alldebrid_api_key": ""},
    ],
    ids=["instance", "service", "cle"],
)
async def test_without_authorization_nothing_is_asked(build, debrid, change):
    bridge = await build(one(debrid), **change)
    assert await titles(bridge) == []
    assert debrid.redirectors() == 0 and debrid.infos() == 0


@pytest.mark.parametrize(
    ("code", "state"),
    [("MAINTENANCE", "unavailable"), ("AUTH_BLOCKED", "authentication_required")],
)
async def test_an_unverifiable_page_is_never_a_cached_empty_result(build, debrid, code, state):
    releases = one(debrid)
    page = releases[0]["mirrors"][0]["url"]
    links, debrid.state.pages[page] = debrid.state.pages[page], code
    # Le bilan partiel est gardé peu de temps ; ici pas du tout.
    bridge = await build(releases, cache_ttl_partial=0)
    first = await bridge.client.get(
        "/api", params={"apikey": "nzb-key", "t": "tvsearch", "imdbid": SERIES, "season": 1}
    )
    # Ni absent ni mort : à revoir, et le total n'est pas présenté comme exact.
    assert first.headers["X-DDL-Total-Exact"] == "false", first.headers
    assert bridge.services.inspection.status()["results"] == {state: 1}
    debrid.state.pages[page] = links
    bridge.services.db.execute("DELETE FROM resolutions")  # une minute plus tard
    if state == "authentication_required":
        # Compte refusé : plus aucun appel avant le délai, pour toutes les instances.
        assert await titles(bridge) == [] and debrid.redirectors() == 1
    else:
        assert len(await titles(bridge)) == 1 and debrid.redirectors() == 2


async def test_the_profile_can_opt_out(bridge_factory, tmp_path, debrid):
    profiles = tmp_path / "config" / "profiles.yaml"
    profiles.parent.mkdir(parents=True, exist_ok=True)
    profiles.write_text("profiles:\n  default:\n    debrid_inspection: false\n", encoding="utf-8")
    conf = plugin(tmp_path, one(debrid))
    bridge = await bridge_factory([conf], **settings(debrid))
    assert await titles(bridge) == []
    assert debrid.redirectors() == 0 and debrid.infos() == 0


async def test_the_plugin_can_qualify_before_publishing(build, debrid):
    """Parcours B : ``context.debrid`` pendant la recherche."""
    releases = one(debrid)
    absent = debrid.page("e2", (f"{episode(2)}.mkv", 1), host="hote-inconnu.invalid")
    releases.append(entry("s01e02", episode(2), SERIES, absent))
    bridge = await build(releases, verify=True)
    (item,) = (await search(bridge)).findall("channel/item")
    assert int(item.find("enclosure").get("length")) == GOOD[1]
    # Le noyau réutilise le constat obtenu par le plugin.
    assert debrid.redirectors() == 2 and debrid.infos() == 2


async def test_no_address_and_no_key_in_logs_or_console(build, debrid, caplog):
    caplog.set_level("DEBUG")
    releases = one(debrid)
    debrid.state.pages[releases[0]["mirrors"][0]["url"]] = "MAINTENANCE"
    good = debrid.page("e2", (f"{episode(2)}.mkv", GOOD[1]))
    releases.append(entry("s01e02", episode(2), SERIES, good))
    bridge = await build(releases, verify=True)
    assert len(await titles(bridge)) >= 1
    console = await bridge.client.get("/admin/api/rdt", headers={"X-Api-Key": "admin-key"})
    for text in (caplog.text, console.text):
        assert KEY not in text and "/virtual/" not in text
        assert "pages.example.invalid/e" not in text and "rapidgator.net/file" not in text


async def test_a_rate_limit_stops_the_account_and_marks_the_answer_partial(build, debrid):
    releases = one(debrid)
    releases.append(entry("s01e02", episode(2), SERIES, debrid.page("e2", (GOOD[0], 1))))
    debrid.state.throttle = 120
    bridge = await build(releases)
    answer = await bridge.client.get(
        "/api", params={"apikey": "nzb-key", "t": "tvsearch", "imdbid": SERIES, "season": 1}
    )
    assert answer.headers["X-DDL-Total-Exact"] == "false"
    calls = debrid.redirectors()
    assert calls <= 2  # au plus les appels déjà partis
    bridge.services.db.execute("DELETE FROM resolutions")
    assert await titles(bridge) == [] and debrid.redirectors() == calls  # Retry-After
    status = bridge.services.inspection.status()
    assert status["state"] == "limite_api" and 0 < status["retry_in_seconds"] <= 120


async def test_a_plugin_that_cannot_verify_reports_a_partial_search(build, debrid):
    releases = one(debrid)
    debrid.state.throttle = 60
    bridge = await build(releases, verify=True)
    answer = await bridge.client.get(
        "/api", params={"apikey": "nzb-key", "t": "tvsearch", "imdbid": SERIES, "season": 1}
    )
    assert answer.headers["X-DDL-Search-Partial"] == "true"
    report = bridge.services.last_qualification["newznab"]["provider_reports"][0]
    assert report["error"] == "resultat_partiel" and report["inspection"] == {"rate_limited": 1}
    assert bridge.services.engine.breaker.state("pages")["state"] == "closed"


async def test_instances_never_share_what_they_learned(bridge_factory, tmp_path, debrid):
    releases = one(debrid)
    other = [{**releases[0], "name": releases[0]["name"].replace("-GRP", "-AUTRE")}]
    confs = [plugin(tmp_path, releases), plugin(tmp_path, other, "autres")]
    bridge = await bridge_factory(confs, **settings(debrid))
    await titles(bridge)
    # La même page, demandée par chaque instance : aucun constat n'est partagé.
    assert debrid.redirectors() == 2


@pytest.mark.parametrize("first", ["autorise", "refuse"])
async def test_a_profile_verdict_never_serves_another_profile(
    bridge_factory, tmp_path, debrid, first
):
    profiles = tmp_path / "config" / "profiles.yaml"
    profiles.parent.mkdir(parents=True, exist_ok=True)
    profiles.write_text("profiles:\n  sobre:\n    debrid_inspection: false\n", encoding="utf-8")
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **settings(debrid))
    token = bridge.services.tokens.create("sobre", "essai")

    async def refused() -> None:
        await bridge.streams(f"{SERIES}:1:1", "series", token=token)

    if first == "refuse":
        await refused()
        assert debrid.redirectors() == 0
        assert len(await titles(bridge)) == 1
    else:
        assert len(await titles(bridge)) == 1
        calls = debrid.redirectors()
        assert await bridge.streams(f"{SERIES}:1:1", "series", token=token) == []
        assert debrid.redirectors() == calls


async def test_stream_unlocks_the_qualified_link_and_creates_no_task(build, debrid, rdt):
    bridge = await build(
        one(debrid),
        rdt=rdt,
        stream_alldebrid_enabled=True,
        stream_alldebrid_api_key=KEY,
    )
    (stream,) = await bridge.streams(f"{SERIES}:1:1", "series")
    assert stream["url"].startswith("http://bridge.test/play/")
    assert "/virtual/" not in json.dumps(stream) and "rapidgator" not in stream["url"]
    assert debrid.calls("/v4/link/unlock") == 0
    response = await bridge.client.get(stream["url"].removeprefix("http://bridge.test"))
    assert response.status_code == 302, response.text
    assert response.headers["location"].startswith(f"{debrid.url}/dl/")
    assert debrid.calls("/v4/link/unlock") == 1
    assert not rdt.items and not rdt.link_posts


async def test_delivery_is_refused_when_rdt_uses_another_debrider(build, debrid, rdt):
    rdt.provider = "TorBox"
    bridge = await build(one(debrid), rdt=rdt)
    assert await titles(bridge) == []
    excluded = bridge.services.last_qualification["newznab"]
    assert debrid.infos() == 1, excluded  # qualifié, puis écarté à cause de RDT
    assert "debrideur_incompatible" in json.dumps(excluded), excluded


def test_the_dry_run_command_reports_without_any_address(tmp_path, debrid, monkeypatch, capsys):
    conf = plugin(tmp_path, one(debrid))
    (tmp_path / "config" / "providers.yaml").write_text(
        yaml.safe_dump({"providers": [conf]}), encoding="utf-8"
    )
    for name, value in settings(debrid).items():
        monkeypatch.setenv(name.upper(), str(value))
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    code = main(
        ["inspect-check", "--provider", "pages", "--query", "Serie Exemple", "--season", "1"]
    )
    out = capsys.readouterr().out
    report = json.loads(out.strip().splitlines()[-1])
    assert code == 0 and report["releases"][0]["states"] == {"ready": 1}, report
    assert report["releases"][0]["file_sizes"] == [GOOD[1]]
    assert KEY not in out and "://" not in out
    assert debrid.calls("/v4/link/unlock") == 0
    assert not (tmp_path / "data" / "ddl-bridge.sqlite").exists()


async def test_each_part_of_a_multipart_edition_is_read_from_its_own_page(build, debrid, rdt):
    releases = one(debrid)
    stem = episode(1)
    pages = [debrid.page(f"partie{n}", (f"{stem}.part{n}.rar", 1_500_000_000)) for n in (1, 2)]
    releases[0]["mirrors"] = [
        {**mirror(url), "package": "lot", "part": n, "parts_total": 2}
        for n, url in enumerate(pages, 1)
    ]
    bridge = await build(releases, rdt=rdt)
    (item,) = (await search(bridge)).findall("channel/item")
    assert int(item.find("enclosure").get("length")) == 3_000_000_000
    rdt.add_file((await bridge.nzb(item)).content, "sonarr")
    await process(bridge)
    assert rdt.link_posts[0]["links"].count("/virtual/") == 2


async def test_a_virtual_link_is_not_offered_while_the_rdt_debrider_is_unknown(
    bridge_factory, tmp_path, debrid
):
    values = settings(debrid)
    del values["rdt_debrid_provider"]  # la valeur par défaut ne prouve rien
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **values)
    assert await titles(bridge) == []
    q = bridge.services.last_qualification["newznab"]
    assert q["excluded_candidates"] == {"debrideur_inconnu": 1}, q
    assert q["total_exact"] is False


async def test_one_diverging_mirror_never_retires_the_good_one(build, debrid, rdt):
    releases = one(debrid)
    other = debrid.page("autre", (f"{episode(1)}.mkv", GOOD[1] // 2))
    releases[0]["mirrors"].append(mirror(other))
    # La taille de référence vient de la préqualification faite par le plugin.
    bridge = await build(releases, rdt=rdt, verify=True)
    assert len(await titles(bridge)) == 1
    bridge.services.db.execute("DELETE FROM resolutions")
    (item,) = (await search(bridge)).findall("channel/item")
    rdt.add_file((await bridge.nzb(item)).content, "sonarr")
    await process(bridge)
    assert rdt.link_posts[0]["links"].count("/virtual/") == 1
    row = bridge.services.db.fetchone("SELECT superseded FROM releases")
    assert not row["superseded"]


@pytest.mark.parametrize(
    ("error", "verdict"),
    [("LINK_TEMPORARY_UNAVAILABLE", "erreur_reseau"), ("LINK_DOWN", "archive_incomplete")],
)
async def test_half_an_archive_is_never_delivered(build, debrid, error, verdict):
    stem = episode(1)
    releases = one(debrid, (f"{stem}.part1.rar", 100), (f"{stem}.part2.rar", 100))
    second = debrid.state.pages[releases[0]["mirrors"][0]["url"]][1]
    debrid.state.files[second].error = error
    bridge = await build(releases)
    assert await titles(bridge) == []
    q = bridge.services.last_qualification["newznab"]
    assert list(q["excluded_candidates"]) in (["error"], ["unavailable"]), q
    stored = [r["payload"] for r in bridge.services.db.fetchall("SELECT payload FROM resolutions")]
    assert any(verdict in payload for payload in stored), stored
    assert q["total_exact"] is (error == "LINK_DOWN")  # passager : à revoir


async def test_a_missing_key_never_marks_a_version_as_dead(build, debrid):
    bridge = await build(one(debrid), debrid_inspection_alldebrid_api_key="")
    assert await titles(bridge) == []
    assert bridge.services.last_qualification["newznab"]["total_exact"] is False


async def test_the_intent_of_the_core_wins_over_the_plugin_one(build, debrid):
    bridge = await build(one(debrid))
    instance = bridge.services.registry.instances["pages"]
    page = bridge.services.registry.instances["pages"].provider._entries()["s01e01"].mirrors[0]
    source = DebridSource(release_ref="r", origin_ref="m", kind="redirector", url=page.url)
    async with instance.inspecting("grab", 5):
        result = await instance.provider.context.debrid.inspect(source, intent="search")
    assert result.state == "ready"


async def test_links_filtered_while_unverifiable_are_not_remembered(build, debrid):
    releases = one(debrid)
    releases[0]["mirrors"].append(mirror(debrid.page("autre", GOOD)))
    bridge = await build(releases)
    instance = bridge.services.registry.instances["pages"]
    original = instance.provider.get_links

    async def filtering(release):
        kept = []
        for link in await original(release):
            source = DebridSource(
                release_ref=release.ref, origin_ref=link.url, kind="redirector", url=link.url
            )
            result = await instance.provider.context.debrid.inspect(source, intent="search")
            if result.state == "ready":
                kept.append(link)
        debrid.state.throttle = 0
        return kept

    instance.provider.get_links = filtering
    debrid.state.throttle = 1
    await titles(bridge)
    assert not bridge.services.resolver._links
    assert bridge.services.last_qualification["newznab"]["total_exact"] is False


async def test_a_movie_variant_opting_out_does_not_hide_series(bridge_factory, tmp_path, debrid):
    profiles = tmp_path / "config" / "profiles.yaml"
    profiles.parent.mkdir(parents=True, exist_ok=True)
    profiles.write_text(
        "profiles:\n  default:\n    debrid_inspection: false\n  default-series: {}\n",
        encoding="utf-8",
    )
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **settings(debrid))
    # Flux des nouveautés : aucun type demandé, chaque release suit sa variante.
    feed = await bridge.items(t="search")
    assert [i.findtext("title") for i in feed] and debrid.redirectors() == 1


async def test_the_console_diagnosis_respects_the_profile(bridge_factory, tmp_path, debrid):
    profiles = tmp_path / "config" / "profiles.yaml"
    profiles.parent.mkdir(parents=True, exist_ok=True)
    profiles.write_text("profiles:\n  sobre:\n    debrid_inspection: false\n", encoding="utf-8")
    bridge = await bridge_factory([plugin(tmp_path, one(debrid))], **settings(debrid))
    wanted = DiagnosticRequest(
        kind="season", query="Serie Exemple", season=1, profile="sobre", qualify=3
    )
    report = await diagnose(bridge.services, wanted)
    assert report["groups"] and debrid.redirectors() == 0


async def test_a_search_asks_the_debrid_service_a_bounded_number_of_times(build, debrid):
    releases = [
        entry(f"s01e{n:02d}", episode(n), SERIES, debrid.page(f"e{n}", (f"{episode(n)}.mkv", 100)))
        for n in range(1, 8)
    ]
    bridge = await build(releases, debrid_inspection_max_per_search=4)
    assert len(await titles(bridge)) == 4 and debrid.redirectors() == 4
    assert bridge.services.last_qualification["newznab"]["total_exact"] is False
    bridge.services.db.execute("DELETE FROM resolutions")
    assert len(await titles(bridge)) == 7 and debrid.redirectors() == 7  # le reste ensuite


async def test_the_manual_links_export_never_shows_a_virtual_link(build, debrid):
    bridge = await build(one(debrid))
    assert len(await titles(bridge)) == 1
    row = bridge.services.db.fetchone("SELECT id FROM releases")
    answer = await bridge.client.get(
        f"/diagnostics/releases/{row['id']}/links", headers={"X-Api-Key": "admin-key"}
    )
    assert answer.status_code == 200 and "/virtual/" not in answer.text
