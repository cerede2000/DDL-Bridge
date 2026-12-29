"""La recette des cinq faux sites à travers le vrai registre, le vrai moteur, la
vraie remise et le double RDT.

Ici FlareSolverr est un DOUBLE : il passe par le vrai filtre puis fabrique le DOM
que le script de la page produirait. Ce module prouve la logique du bridge et du
fournisseur, pas l'exécution de JavaScript : celle-là est prouvée par
``lab/recette_test.sh``, avec le vrai conteneur.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import shutil
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from conftest import browse_through, make_settings
from ddl_bridge.resolve.renderer import Outcome, Verdict

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "examples/providers/recette_coquille"
_spec = importlib.util.spec_from_file_location("recette_sites", ROOT / "lab/recette/sites.py")
sites = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sites)


@pytest.fixture
def web():
    sites.Handler.hits.clear()
    sites.Handler.changed.clear()
    sites.Handler.echo = False
    server = sites.serve("127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


class SimulatedBrowser:
    """SIMULÉ : demande la page au filtre, puis écrit ce que son script écrirait."""

    host, port, timeout_ms, concurrency = "127.0.0.1", 1, 20000, 1

    def __init__(self) -> None:
        self.urls: list[str] = []

    async def request(self, url, budget, grace=5.0, proxy="", **extra):
        self.urls.append(url)
        body = await asyncio.to_thread(browse_through, {"url": url, "proxy": {"url": proxy}})
        html = body.decode()
        _, site, _, ref = urlsplit(url).path.split("/")
        episode = int(ref.rsplit("e", 1)[1])
        behaviour = next(b for e, s, b in sites.occurrences() if (e, s) == (episode, site))
        behaviour = sites.Handler.changed.get((site, episode), behaviour)
        revision = 2 if behaviour == "drift" else 1
        token = f' data-turnstile="{sites.TEST_TOKEN}"' if behaviour == "turnstile" else ""
        inside = (
            '<table id="liens"></table>'
            if behaviour == "empty"
            else f'<a id="destination" href="{sites.destination(episode)}">lien</a>'
        )
        block = (
            f'<div data-rendered="rendu-js" data-edition="{ref}" data-revision="{revision}" '
            f'data-season="1" data-episode="{episode}" data-type="episode"{token}>{inside}</div>'
        )
        return Outcome(Verdict.OK, url=url, html=html.replace("</body>", block + "</body>"))

    async def close(self) -> None:
        pass


@pytest.fixture
async def recette(bridge_factory, tmp_path, web, rdt):
    directory = make_settings(tmp_path).config_dir / "providers/recette_coquille"
    shutil.copytree(EXAMPLE, directory)
    providers = [
        {
            "id": name,
            "type": "recette_coquille",
            "enabled": True,
            "trusted": True,
            "private_hosts": ["127.0.0.1"],
            "allow_render": True,
            "render_pages": [f"{web}/{name}/p/"],
            "render_wait_seconds": 1,
            "render_turnstile_test": True,
            "config": {"base_url": f"{web}/{name}"},
        }
        for name in sites.SITES
    ]

    async def build():
        bridge = await bridge_factory(
            providers,
            demo=False,
            rdt_link_delivery_enabled=True,
            rdt_base_url=rdt.url,
            rdt_username="bridge",
            rdt_password="secret-rdt",
            rdt_debrid_provider="alldebrid",
            rdt_supported_hosters=(sites.HOSTER,),
            flaresolverr_enabled=True,
            flaresolverr_url="http://127.0.0.1:1/v1",
            flaresolverr_proxy_host="127.0.0.1",
            qualify_budget_seconds=60,
            max_qualify=100,
        )
        bridge.browser = bridge.services.renderer.backend = SimulatedBrowser()
        return bridge

    return build


async def offered(bridge) -> dict[int, object]:
    items = await bridge.items(t="tvsearch", q="Stick", season="1", limit="100")
    return {int(i.findtext("title").split("S01E")[1][:2]): i for i in items}


async def grab(bridge, rdt, item) -> str:
    """Sonarr : le NZB, ajouté à RDT en catégorie « sonarr »."""
    response = await bridge.nzb(item)
    assert response.status_code == 200
    rdt.add_file(response.content, category="sonarr")
    return next(reversed(rdt.items))


async def deliver(bridge, post: str, *, rounds: int = 8) -> str:
    state = ""
    for _ in range(rounds):
        bridge.services.db.execute("UPDATE deliveries SET next_attempt_at = 0")
        state = await bridge.services.delivery.process(post)
        if state not in ("pending", "waiting_rdt"):
            break
    return state


USABLE = {1, 2, 4, 5, 6, 7, *range(12, 34)}


async def test_references_are_deduplicated_and_every_failure_has_a_reason(recette):
    assert len(sites.occurrences()) == 41
    assert len({episode for episode, _, _ in sites.occurrences()}) == 33
    bridge = await recette()
    search = await offered(bridge)
    assert set(search) == USABLE
    report = bridge.services.last_qualification["newznab"]
    assert {r["provider"] for r in report["provider_reports"]} == set(sites.SITES)
    assert all(r["status"] == "ok" for r in report["provider_reports"])
    reasons = {
        episode: {
            sites.Handler.changed.get((site, e), b)
            for e, site, b in sites.occurrences()
            if e == episode
        }
        for episode in set(range(1, 34)) - USABLE
    }
    assert set(reasons) == {3, 8, 9, 10, 11}
    rows = bridge.services.db.fetchall("SELECT payload FROM resolutions")
    details = {r["payload"].split('"detail":"')[1].split('"')[0] for r in rows}
    assert {"grille_vide", "contrat_modifie", "http_404"} <= details
    # Le défi n'est ni mémorisé comme un refus, ni confié au navigateur.
    assert "human_verification" not in details
    protected = [u for u in bridge.browser.urls if u.endswith(("s1/p/stick-s01e02",))]
    assert not protected
    assert bridge.services.db.count("SELECT COUNT(*) FROM interactions") >= 1
    # Direct : aucun navigateur.
    assert not any(u.endswith("s3/p/stick-s01e05") for u in bridge.browser.urls)


async def test_one_edition_one_link_one_post(recette, rdt, caplog):
    bridge = await recette()
    search = await offered(bridge)
    caplog.set_level(logging.INFO, "ddl_bridge")
    post = await grab(bridge, rdt, search[1])
    await asyncio.gather(
        bridge.services.delivery.process(post), bridge.services.delivery.process(post)
    )
    assert await deliver(bridge, post) == "submitted"
    assert [p["links"] for p in rdt.link_posts] == [sites.destination(1)]
    assert rdt.items[post]["category"] == "sonarr"
    assert len(rdt.items) == 1 and len(rdt.items[post]["downloads"]) == 1
    assert not any("UploadDdlLinks" in call for call in rdt.calls)
    # Recherche, résolution, rendu et livraison portent la même édition.
    release = bridge.services.delivery.get(post).release_id[:12]
    lines = [r.getMessage() for r in caplog.records]
    delivered = next(line for line in lines if line.startswith("liens remis"))
    assert f"édition={release}" in delivered
    member = delivered.split("via=")[1].split(":")[1]
    assert any(f"édition={member} phase=remise : hoster_link" in line for line in lines)
    assert any(line.startswith("rendu pour") and f"édition={member}" in line for line in lines)
    assert not any(sites.HOSTER in line for line in lines)  # aucun lien au journal


async def test_a_lost_answer_a_second_click_and_a_restart_send_nothing_again(recette, rdt):
    bridge = await recette()
    search = await offered(bridge)
    post = await grab(bridge, rdt, search[1])
    rdt.drop_after_post = True
    assert await deliver(bridge, post, rounds=1) == "waiting_rdt"
    assert bridge.services.delivery.get(post).send_state == "uncertain"
    await grab(bridge, rdt, search[1])  # second clic
    assert len(rdt.items) == 1
    restarted = await recette()
    reads = rdt.calls.count("GET /Api/Torrents/Ddl")
    assert await deliver(restarted, post) == "submitted"
    assert rdt.calls.count("GET /Api/Torrents/Ddl") > reads  # relu avant tout renvoi
    assert len(rdt.link_posts) == 1


async def test_no_suitable_mirror_sends_nothing(recette, rdt):
    bridge = await recette()
    search = await offered(bridge)
    post = await grab(bridge, rdt, search[4])
    sites.Handler.changed[("s2", 4)] = "gone"
    sites.Handler.changed[("s5", 4)] = "protected"
    bridge.services.db.execute("DELETE FROM resolutions")
    bridge.services.resolver._links.clear()
    assert await deliver(bridge, post, rounds=2) == "waiting_user"
    assert not rdt.link_posts


async def test_a_quota_is_respected(recette):
    bridge = await recette()
    sites.Handler.changed[("s3", 12)] = "quota"
    for _ in range(3):
        await offered(bridge)
    asked = [p for _, p in sites.Handler.hits if p == "/s3/p/stick-s01e12"]
    assert len(asked) == 1
