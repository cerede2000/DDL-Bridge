"""La surface publique du SDK 2.0 : importable, documentée, sans rupture."""

from __future__ import annotations

from pathlib import Path

from ddl_bridge import sdk

# Publiés par le SDK 1.0 à 1.2 : aucun ne doit disparaître.
SDK_1_2 = """
    SDK_VERSION Candidate DebridInspector DebridSource Fetched HealthStatus Inspection
    InspectionFile InspectionIntent InspectionState InteractionRequired InteractionResume
    InteractionSignal LinkDelivery Media MediaType OperationSignal PageRenderer Provider
    ProviderContext ProviderError ProviderManifest ProviderOperationError RateLimited Release
    RenderCapability RenderFailure RenderResult Resolution ResolutionState SafeHttp
    SearchOutcome SearchQuery contradiction edition_key parse_retry_after release_identity
    substituted valid_candidates
"""
NEW_IN_1_3 = """
    ParsedRelease canonical_value dotted has_french_audio metadata_languages normalize_title
    parse_episode parse_release parse_size release_from_name title_key
"""
NEW_IN_2_0 = "ResolvedLink SolverError SolverService TurnsolverResponse"


def test_nothing_was_removed_and_every_export_exists():
    published = SDK_1_2.split() + NEW_IN_1_3.split() + NEW_IN_2_0.split()
    assert set(published) == set(sdk.__all__)
    for name in sdk.__all__:
        assert getattr(sdk, name) is not None


def test_the_guide_examples_run():
    guide = Path(__file__).resolve().parents[1] / "docs" / "PLUGINS-SDK13.md"
    blocks = guide.read_text(encoding="utf-8").split("```python\n")[1:]
    assert blocks
    for block in blocks:
        exec(compile(block.split("```")[0], "guide", "exec"), {})
