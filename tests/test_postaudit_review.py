"""Relecture des correctifs post-audit : cas limites de la vérification."""

from __future__ import annotations

import asyncio

from conftest import catalog_provider
from ddl_bridge.sdk.contracts import Candidate, SearchQuery
from test_limits import page, release

KEY = {"X-Api-Key": "admin-key"}


async def test_a_source_that_eats_the_whole_budget_ends_up_paused(
    bridge_factory, tmp_path, media, monkeypatch
):
    slow = [release("a", "2160p", True, media=media)]
    healthy = [release("b", "1080p", True, media=media)]
    bridge = await bridge_factory(
        [
            catalog_provider(tmp_path, slow, name="lente"),
            catalog_provider(tmp_path, healthy, name="saine"),
        ]
    )
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", 0.3)

    async def hang(item):
        await asyncio.sleep(30)

    bridge.services.registry.instances["lente"].provider.details = hang
    # 0.2.2 : la source saine est servie dès la première demande (auparavant à la
    # quatrième, une fois la source lente mise en pause).
    for _ in range(4):
        guids, _, headers = await page(bridge)
        assert len(guids) == 1 and headers["x-ddl-qualification-status"] == "complete"
    assert bridge.services.resolver.paused("lente")


async def test_a_resolution_limit_looks_past_the_first_groups(bridge_factory, tmp_path, media):
    catalog = [release(f"h{n:02d}", "2160p", True, media=media) for n in range(35)]
    catalog.append(release("b", "1080p", True, media=media))
    for entry in catalog:
        entry["links"] = [{"url": f"{media}/media/{entry['id']}.mp4"}]
        entry["imdb_id"] = "tt1727587"
    bridge = await bridge_factory([catalog_provider(tmp_path, catalog)])
    config = bridge.services.settings.config_dir
    config.mkdir(parents=True, exist_ok=True)
    (config / "profiles.yaml").write_text(
        "profiles:\n  default: {max_per_resolution: 1}\n", encoding="utf-8"
    )
    from ddl_bridge.config_reload import snapshot

    assert await bridge.services.reload_configuration(snapshot(config))
    assert len(await bridge.streams("tt1727587")) == 2


async def test_a_page_cursor_never_jumps_forward(bridge_factory, tmp_path, media):
    catalog = [release(f"d{n}", "2160p", False, media=media) for n in range(2)]
    catalog += [release(f"e{n}", "1080p", True, media=media) for n in range(5)]
    bridge = await bridge_factory([catalog_provider(tmp_path, catalog)], max_qualify=1)
    first, _, _ = await page(bridge, limit=2)  # budget épuisé : une version
    second, _, _ = await page(bridge, limit=2)  # verdicts en cache : deux
    assert len(first) == 1 and len(second) == 2
    following, _, _ = await page(bridge, limit=2, offset=2)
    # 0.2.3 : la suite est celle de la dernière page répondue. La 0.2.2 reprenait
    # après ``first`` et renvoyait ``second[1]`` ; un client avançant de sa taille
    # de page comptait ce doublon dans le total et manquait la fin (48 sur 60).
    assert following and not set(following) & set(second)


async def test_the_diagnostic_compares_nothing_that_production_would_not(
    bridge_factory, tmp_path, media
):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [release("a", "1080p", True, media=media)])]
    )
    await page(bridge)
    services = bridge.services
    item = services.engine.load(services.db.fetchone("SELECT id FROM releases")["id"])
    one = Candidate(url="https://1fichier.com/?un", size=1_000_000_000)
    two = Candidate(url="https://1fichier.com/?deux", size=3_000_000_000)
    services.db.execute("DELETE FROM observed")
    assert services.resolver._unchanged(item, item.release, [one]) == [one]
    # Un second miroir apparaît au même emplacement : plus rien à comparer.
    watcher = services.resolver.observer()
    assert watcher._unchanged(item, item.release, [one, two]) == [one, two]
    assert not item.superseded


async def test_a_diagnostic_verdict_does_not_stick_to_its_cached_answer(
    bridge_factory, tmp_path, media
):
    bridge = await bridge_factory(
        [catalog_provider(tmp_path, [release("a", "1080p", True, media=media)])]
    )
    engine = bridge.services.engine
    instance = bridge.services.registry.instances["catalogue"]
    query = SearchQuery(text="Film")
    first = await engine.provider_results(instance, query, publish=False)
    again = await engine.provider_results(instance, query, publish=False)
    again.items[0].superseded = True
    third = await engine.provider_results(instance, query, publish=False)
    assert first.items and third.report.cached and not third.items[0].superseded
