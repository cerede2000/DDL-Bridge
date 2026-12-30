"""Les essais de contrat remis aux projets de plugins, sur nos exemples."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import pytest

from ddl_bridge.sdk import MediaType, Provider, ProviderContext, SearchQuery
from ddl_bridge.testing.debrid_contract import (
    ScriptedInspector,
    check_provider,
    example_inspections,
    inspection,
)

EXAMPLES = Path(__file__).parents[1] / "examples/providers"
SERIES = SearchQuery(text="Serie Exemple", media_type=MediaType.SERIES, season=1)


def load(name: str, config: dict, tmp_path) -> Provider:
    from ddl_bridge.providers import registry

    shutil.copytree(EXAMPLES / name, tmp_path / name)
    cls = registry._load_class(tmp_path / name, "provider:" + _class_name(name), f"contract_{name}")
    context = ProviderContext(name, cls.config_model(**config), None, logging.getLogger(name))
    return cls(context)


def _class_name(name: str) -> str:
    return {"example_debrid": "ExampleDebrid", "example_catalog": "CsvCatalogProvider"}[name]


@pytest.mark.parametrize("verify", [False, True])
async def test_the_debrid_example_keeps_the_contract(tmp_path, verify):
    catalogue = EXAMPLES / "example_debrid/catalogue.exemple.json"
    provider = load("example_debrid", {"path": catalogue, "verify_on_search": verify}, tmp_path)
    assert await check_provider(provider, SERIES) == []


async def test_a_direct_sdk_1_0_plugin_is_unchanged(tmp_path):
    catalogue = tmp_path / "liens.csv"
    catalogue.write_text(
        "name;url\nSerie.Exemple.S01E01.FRENCH.1080p.WEB.x264-GRP;https://1fichier.com/?a\n",
        encoding="utf-8",
    )
    provider = load("example_catalog", {"path": catalogue}, tmp_path)
    assert await check_provider(provider, SERIES) == []


async def test_a_plugin_that_drops_on_uncertainty_is_reported(tmp_path):
    catalogue = EXAMPLES / "example_debrid/catalogue.exemple.json"
    provider = load("example_debrid", {"path": catalogue, "verify_on_search": True}, tmp_path)
    original = provider._verified

    async def strict(entry, release):
        found = await original(entry, release)
        debrid = provider.context.debrid
        return None if debrid and debrid.default.state == "rate_limited" else found

    provider._verified = strict
    violations = await check_provider(provider, SERIES)
    assert violations == ["constat « rate_limited » : une release a été retirée"]


async def test_the_example_filters_only_on_a_definitive_refusal(tmp_path):
    catalogue = EXAMPLES / "example_debrid/catalogue.exemple.json"
    provider = load("example_debrid", {"path": catalogue, "verify_on_search": True}, tmp_path)
    provider.context.debrid = ScriptedInspector()  # not_found partout
    assert await provider.search(SERIES) == []
    good = "Serie.Exemple.2025.S01E01.FRENCH.1080p.WEB.x264-GRP.mkv"
    provider.context.debrid = ScriptedInspector(
        {"https://pages.example.invalid/s01e01-b": inspection("ready", good, size=42)}
    )
    (release,) = await provider.search(SERIES)
    assert release.size == 42


def test_one_serialized_example_per_state():
    examples = example_inspections()
    assert len(examples) == 14
    for state, value in examples.items():
        assert value.state == state and "://" not in value.model_dump_json()
