"""Rechargement à chaud et métadonnées sur des catalogues fictifs."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml

from conftest import catalog_provider, make_settings, wait_until
from ddl_bridge.config_reload import snapshot
from ddl_bridge.parsing.release import metadata_languages, parse_release
from ddl_bridge.profiles import Profile
from ddl_bridge.providers.builtin.common import release_from_name
from ddl_bridge.sdk import MediaType, SearchQuery
from ddl_bridge.services import Services

QUERY = SearchQuery(text="Film Test", media_type=MediaType.MOVIE)


def write_yaml(path: Path, content: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(yaml.safe_dump(content), encoding="utf-8")
    temporary.replace(path)


def provider(tmp_path, name="source", quality="1080p", language="VFF"):
    return catalog_provider(
        tmp_path,
        [
            {
                "id": "test",
                "name": f"Film.Test.2026.{language}.{quality}.WEB-DL",
                "size": 1234,
                "links": [],
            }
        ],
        name,
    )


@pytest.mark.parametrize(
    ("name", "audio", "expected"),
    [
        ("Film.Test.2026.1080p", "", ()),
        ("Film.Test.2026.MULTI.1080p", "", ("MULTI",)),
        ("Film.Test.2026.VOSTFR.1080p", "", ("VOSTFR",)),
        ("Film.Test.2026.MULTI.VFF.1080p", "MULTI", ("MULTI", "VFF")),
        ("Film.Test.2026.VFF.1080p", "VO", ("VO",)),
        ("Film.Test.2026.1080p", "VFI", ("VFI",)),
    ],
)
def test_language_evidence(name, audio, expected):
    assert metadata_languages(name, audio) == expected


@pytest.mark.parametrize(
    ("label", "resolution"),
    [
        ("Full HD WEBRip", "1080p"),
        ("1920x1080", "1080p"),
        ("3840×2160", "2160p"),
        ("1280x720", "720p"),
        ("WEBRip", None),
        ("HD", None),
    ],
)
def test_resolution_evidence(label, resolution):
    assert parse_release(label).resolution == resolution


def test_rejections_are_explained():
    profile = Profile(require_french_audio=True, resolutions=("1080p",), max_size_gb=1)
    assert (
        profile.reject_reason(release_from_name("a", "Film.Test.MULTI.1080p")) == "langue_audio_fr"
    )
    assert profile.reject_reason(release_from_name("a", "Film.Test.VFF.720p")) == "resolution"
    assert (
        profile.reject_reason(release_from_name("a", "Film.Test.VFF.1080p", size="2 GiB"))
        == "taille"
    )


async def test_same_display_name_different_references_remain_distinct(bridge_factory, tmp_path):
    name = "Film.Test.2026.VFF.1080p.WEB-DL"
    bridge = await bridge_factory(
        [
            catalog_provider(
                tmp_path,
                [
                    {"id": "a", "name": name, "size": 1234, "links": []},
                    {"id": "b", "name": name, "size": 1234, "links": []},
                ],
            )
        ]
    )
    result = await bridge.services.engine.search(Profile(), QUERY)
    assert len(result.groups) == 2
    assert len({g.primary.id for g in result.groups}) == 2


async def test_profiles_watch_and_invalid_rollback(tmp_path):
    settings = make_settings(tmp_path, config_reload_seconds=0.1)
    settings.config_dir.mkdir()
    profiles = settings.config_dir / "profiles.yaml"
    write_yaml(profiles, {"profiles": {"default": {}, "arr": {}}})
    services = Services(settings, [provider(tmp_path)])
    try:
        await services.start()
        start = services.started_at
        old = services.registry.get("source")
        assert len((await services.engine.search(services.arr_profile, QUERY)).groups) == 1
        write_yaml(profiles, {"profiles": {"default": {}, "arr": {"resolutions": ["720p"]}}})
        await wait_until(lambda: services.config_reload["generation"] == 2)
        assert services.started_at == start
        assert services.registry.get("source") is old
        result = await services.engine.search(services.arr_profile, QUERY)
        assert not result.groups and result.reports[0].rejected == {"profil_resolution": 1}
        profiles.write_text("profiles: [invalid", encoding="utf-8")
        await wait_until(lambda: bool(services.config_reload["last_error"]))
        assert services.config_reload["generation"] == 2
        assert services.arr_profile.resolutions == ("720p",)
        profiles.unlink()
        await asyncio.sleep(0.35)
        assert services.arr_profile.resolutions == ("720p",)
        write_yaml(profiles, {"profiles": {"default": {}, "arr": {}}})
        await wait_until(lambda: services.config_reload["generation"] == 3)
        assert services.config_reload["last_error"] == ""
        assert len((await services.engine.search(services.arr_profile, QUERY)).groups) == 1
    finally:
        await services.close()


async def test_provider_reload_drains_readers_and_invalidates_old(tmp_path):
    settings = make_settings(tmp_path)
    settings.config_dir.mkdir()
    path = settings.config_dir / "providers.yaml"
    entry = provider(tmp_path)
    stable = provider(tmp_path, "stable")
    write_yaml(path, {"providers": [entry, stable]})
    services = Services(settings)
    try:
        await services.registry.start()
        old = services.registry.get("source")
        stable_instance = services.registry.get("stable")
        before = await services.engine.search(Profile(), QUERY)
        old_id = next(
            item.id
            for g in before.groups
            for item in g.members
            if item.release.provider == "source"
        )
        # A new account/catalogue scope requires new identities.
        entry["config"]["refresh_seconds"] = 20
        write_yaml(path, {"providers": [entry, stable]})
        async with services.configuration.read():
            task = asyncio.create_task(services.reload_configuration(snapshot(settings.config_dir)))
            await wait_until(lambda: services.configuration.writers > 0)
            assert not task.done()
            assert services.registry.get("source") is old
        assert await task
        assert services.registry.get("source") is not old
        assert services.registry.get("stable") is stable_instance
        assert services.engine.load(old_id).superseded
        assert services.refusal(old_id, "default")
        updated = await services.engine.search(Profile(), QUERY)
        assert not updated.cached
        assert all(item.id != old_id for g in updated.groups for item in g.members)
        # Invalid provider config: no partial swap.
        active = services.registry.get("source")
        write_yaml(path, {"providers": [entry, entry]})
        assert not await services.reload_configuration(snapshot(settings.config_dir))
        assert services.registry.get("source") is active
        assert services.registry.get("stable") is stable_instance
        # Explicit removal via empty list.
        write_yaml(path, {"providers": []})
        assert await services.reload_configuration(snapshot(settings.config_dir))
        assert services.registry.instances == {}
    finally:
        await services.close()


async def test_provider_reload_automatically(tmp_path):
    settings = make_settings(tmp_path, config_reload_seconds=0.1)
    settings.config_dir.mkdir()
    path = settings.config_dir / "providers.yaml"
    write_yaml(path, {"providers": []})
    services = Services(settings)
    try:
        await services.start()
        write_yaml(path, {"providers": [provider(tmp_path)]})
        await wait_until(lambda: services.registry.get("source") is not None)
        assert services.config_reload["generation"] == 2
    finally:
        await services.close()


async def test_provider_config_changed_while_stopped(tmp_path):
    settings = make_settings(tmp_path)
    settings.config_dir.mkdir()
    path = settings.config_dir / "providers.yaml"
    entry = provider(tmp_path)
    write_yaml(path, {"providers": [entry]})
    first = Services(settings)
    try:
        await first.registry.start()
        old = (await first.engine.search(Profile(), QUERY)).groups[0].primary.id
    finally:
        await first.close()
    entry["config"]["refresh_seconds"] = 40
    write_yaml(path, {"providers": [entry]})
    second = Services(settings)
    try:
        assert second.engine.load(old).superseded
    finally:
        await second.close()


async def test_exact_duplicate_counted_once(bridge_factory, tmp_path):
    bridge = await bridge_factory([provider(tmp_path)])
    instance = bridge.services.registry.get("source")
    original = instance.provider.search

    async def duplicated(query):
        rows = await original(query)
        return rows + rows

    instance.provider.search = duplicated
    result = await bridge.services.engine.search(Profile(), QUERY)
    assert len(result.groups) == 1
    assert result.reports[0].found == 2
    assert result.reports[0].kept == 1
    assert result.reports[0].rejected == {"doublon_exact": 1}
