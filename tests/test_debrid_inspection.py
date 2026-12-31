"""Offline SDK foundation. No service credentials, network or download."""

from __future__ import annotations

import asyncio
import logging
import time

import pytest
import yaml
from pydantic import ValidationError

from ddl_bridge.integrations.debrid_inspection import InspectionBinding, InspectionSession
from ddl_bridge.net.http import DomainLimiter
from ddl_bridge.profiles import Profile
from ddl_bridge.providers.registry import ProviderRegistry
from ddl_bridge.sdk import (
    DebridSource,
    Inspection,
    InspectionFile,
    ProviderContext,
    ProviderManifest,
    SearchQuery,
)


def source(number=0, **overrides):
    args = {
        "release_ref": f"edition-{0 if number < 5 else 1 + (number - 5) // 4}",
        "origin_ref": f"mirror-{number}",
        "url": f"https://fixture.example/metadata/{number}",
        "kind": "standard",
    }
    args.update(overrides)
    return DebridSource(**args)


def ready(*, expires_at=None):
    return Inspection(
        state="ready",
        files=(
            InspectionFile(
                opaque_id="synthetic", filename="test-video.mp4", size=4096, available=True
            ),
        ),
        expires_at=int(time.time()) + 60 if expires_at is None else expires_at,
    )


async def authorize(_source):
    return True


def session(backend, **overrides):
    args = dict(
        intent="search",
        authorize=authorize,
        backend=backend,
        is_current=lambda: True,
        timeout_seconds=2,
        concurrency=4,
        max_requests=64,
    )
    args.update(overrides)
    return InspectionSession(**args)


@pytest.mark.parametrize(
    "url",
    [
        "http://fixture.example/a",
        "https://u:secret@fixture.example/a",
        "https://fixture.example:8080/a",
        "https://fixture.example/#secret",
        "https://fixture.example/has space",
        "https://fixture.example/\\x",
        "https://[bad",
        "file:///data/example",
    ],
)
def test_bad_sources_are_refused_without_input_in_error(url):
    with pytest.raises(ValidationError) as error:
        source(url=url)
    assert url not in str(error.value)


def test_contract_does_not_expose_source_url_or_file_in_repr():
    ref = source(url="https://fixture.example/path?private=synthetic-secret")
    assert "synthetic-secret" not in repr(ref)
    assert "synthetic-secret" not in ref.model_dump_json()
    assert "test-video" not in repr(ready())
    assert "url" not in ready().model_dump_json()
    assert "test-video.mp4" in ready().model_dump_json()


@pytest.mark.parametrize(
    "overrides",
    [
        {"size": True},
        {"size": "4096"},
        {"size": -1},
        {"filename": "../secret"},
        {"filename": "https://fixture.example/file"},
        {"opaque_id": "https://fixture.example"},
        {"available": 1},
        {"api_key": "synthetic-secret"},
    ],
)
def test_invalid_file_fields(overrides):
    args = dict(opaque_id="file", filename="test.mp4", size=4096, available=True)
    args.update(overrides)
    with pytest.raises(ValidationError):
        InspectionFile(**args)


@pytest.mark.parametrize(
    "overrides",
    [
        {"files": ()},
        {"expires_at": None},
        {"expires_at": True},
        {"state": "not_found"},
        {"retry_after": float("inf")},
        {"http_status": "200"},
        {"http_status": 429},
    ],
)
def test_invalid_inspection_result(overrides):
    args = ready().model_dump()
    args.update(overrides)
    with pytest.raises(ValidationError):
        Inspection.model_validate(args)


def test_invalid_multipart():
    for kwargs in (
        {"part": 1},
        {"part": 3, "parts_total": 2, "package": "x"},
        {"part": 1, "parts_total": 2},
    ):
        with pytest.raises(ValidationError):
            source(**kwargs)
    assert source(part=1, parts_total=2, package="p").part == 1


async def test_41_occurrences_33_unique_and_one_result():
    calls = []
    active = peak = 0

    async def backend(ref):
        nonlocal active, peak
        calls.append(ref.origin_ref)
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.005)
            return ready() if ref.origin_ref == "mirror-0" else Inspection(state="unsupported_host")
        finally:
            active -= 1

    inspector = session(backend)
    refs = [source(i) for i in range(33)]
    assert [sum(ref.release_ref == f"edition-{i}" for ref in refs) for i in range(8)] == [
        5,
        *([4] * 7),
    ]
    # Eight repeated occurrences, including the successful reference.
    results = await asyncio.gather(
        *(inspector.inspect(ref, intent="search") for ref in [*refs, *refs[:8]])
    )
    assert len(calls) == len(set(calls)) == 33
    assert len(results) == 41
    assert sum(result.state == "ready" for result in results[:33]) == 1
    assert sum(result.state == "unsupported_host" for result in results[:33]) == 32
    assert peak <= 4
    await inspector.close()


async def test_scope_revocation_during_call_and_no_reuse_across_sessions():
    current = True
    entered, finish = asyncio.Event(), asyncio.Event()
    calls = 0

    async def backend(_ref):
        nonlocal calls
        calls += 1
        entered.set()
        await finish.wait()
        return ready()

    first = session(backend, is_current=lambda: current)
    other = session(backend)
    action = asyncio.create_task(first.inspect(source(), intent="search"))
    await entered.wait()
    current = False
    finish.set()
    assert (await action).state == "expired"
    assert (await first.inspect(source(), intent="search")).state == "denied"
    assert (await other.inspect(source(), intent="search")).state == "ready"
    assert calls == 2
    await first.close()
    await other.close()


async def test_denial_wrong_intent_and_budget():
    calls = 0

    async def backend(_ref):
        nonlocal calls
        calls += 1
        return ready()

    async def deny(_ref):
        return False

    inspector = session(backend, authorize=deny, max_requests=1, concurrency=1)
    assert (await inspector.inspect(source(), intent="grab")).state == "denied"
    assert (await inspector.inspect(source(), intent="search")).state == "denied"
    assert (await inspector.inspect(source(1), intent="search")).state == "budget_exhausted"
    assert calls == 0
    await inspector.close()


async def test_cancel_one_waiter_keeps_other_and_last_cancels_backend():
    started, finish, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def backend(_ref):
        started.set()
        try:
            await finish.wait()
            return ready()
        finally:
            stopped.set()

    inspector = session(backend)
    a = asyncio.create_task(inspector.inspect(source(), intent="search"))
    b = asyncio.create_task(inspector.inspect(source(), intent="search"))
    await started.wait()
    a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await a
    assert not stopped.is_set()
    b.cancel()
    with pytest.raises(asyncio.CancelledError):
        await b
    assert stopped.is_set()
    assert not inspector._flights
    await inspector.close()


async def test_close_cancels_work_and_discards_cache():
    entered, stopped = asyncio.Event(), asyncio.Event()

    async def backend(_ref):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    inspector = session(backend)
    task = asyncio.create_task(inspector.inspect(source(), intent="search"))
    await entered.wait()
    await inspector.close()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()
    assert (await inspector.inspect(source(), intent="search")).state == "denied"


async def test_timeout_and_expired_result():
    async def slow(_ref):
        await asyncio.sleep(10)

    inspector = session(slow, timeout_seconds=0.01)
    assert (await inspector.inspect(source(), intent="search")).state == "timeout"
    await inspector.close()

    async def expired(_ref):
        return ready(expires_at=int(time.time()) - 1)

    inspector = session(expired)
    assert (await inspector.inspect(source(), intent="search")).state == "expired"
    await inspector.close()


async def test_no_negative_cache_or_untrusted_error_text(caplog):
    calls = 0

    async def backend(_ref):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("synthetic-secret https://private.example/path")
        if calls == 2:
            return Inspection(state="rate_limited", retry_after=0.05, http_status=429)
        return ready()

    inspector = session(backend)
    result = await inspector.inspect(source(), intent="search")
    assert result.state == "unavailable"
    assert "synthetic-secret" not in (result.model_dump_json() + caplog.text)
    result = await inspector.inspect(source(), intent="search")
    assert result.state == "rate_limited" and result.retry_after == 0.05
    blocked = await inspector.inspect(source(1), intent="search")
    assert blocked.state == "rate_limited" and calls == 2
    await asyncio.sleep(0.06)
    assert (await inspector.inspect(source(), intent="search")).state == "ready"
    assert (await inspector.inspect(source(), intent="search")).state == "ready"
    assert calls == 3
    await inspector.close()


async def test_invalid_constructed_result_fails_closed():
    async def backend(_):
        return Inspection.model_construct(state="ready", expires_at=None, files=())

    inspector = session(backend)
    assert (await inspector.inspect(source(), intent="search")).state == "invalid_response"
    await inspector.close()


@pytest.mark.parametrize("version", ["1.0", "1.1", "1.2", "1.3"])
def test_sdk_versions(version):
    assert ProviderManifest(sdk_version=version, id="demo", name="Demo", version="1.0.0")


# 1.3 est la mineure courante depuis la 0.9.0 ; la suivante reste refusée.
@pytest.mark.parametrize("version", ["1", "1.a", "1.4", "2.1", "01.2", "1.02"])
def test_invalid_sdk_versions(version):
    with pytest.raises(ValidationError):
        ProviderManifest(sdk_version=version, id="demo", name="Demo", version="1.0.0")


def external(tmp_path, *, version, kind, inspection=False):
    directory = tmp_path / "providers" / kind
    directory.mkdir(parents=True)
    (directory / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "sdk_version": version,
                "id": kind,
                "version": "1.0.0",
                "name": kind,
                "entrypoint": "provider:Fixture",
                "domains": ["fixture.example"],
                "capabilities": ["search", "links"] + (["debrid_inspection"] if inspection else []),
            }
        )
    )
    if not inspection:
        (directory / "provider.py").write_text("""from ddl_bridge.sdk import Provider, Release
class Fixture(Provider):
    async def search(self, query):
        return [Release(ref="edition", name="Fixture 2025", title="Fixture",
                        type="movie", year=2025)]
    async def get_links(self, release):
        return []
""")
        return {"id": kind, "type": kind, "enabled": True, "trusted": True}
    (directory / "provider.py").write_text("""from ddl_bridge.sdk import (
    Provider, Release, SearchOutcome, DebridSource
)
class Fixture(Provider):
    async def search(self, query):
        release = Release(ref="edition", name="Fixture 2025", title="Fixture",
                          type="movie", year=2025)
        if "inspect" in self.context.provider_id:
            if self.context.debrid is None:
                return SearchOutcome(status="partial")
            result = await self.context.debrid.inspect(
                DebridSource(release_ref="edition", origin_ref="mirror",
                             url="https://fixture.example/metadata"),
                intent="search")
            if result.state != "ready":
                return SearchOutcome(status="partial")
            release.size = result.files[0].size
        return [release]
    async def get_links(self, release):
        return []
""")
    return {"id": kind, "type": kind, "enabled": True, "trusted": True}


async def test_registry_old_and_new_context_default_closed(tmp_path):
    registry = ProviderRegistry(DomainLimiter())
    registry.load(
        tmp_path,
        [
            external(tmp_path, version="1.0", kind="legacy"),
            external(tmp_path, version="1.1", kind="older"),
            external(tmp_path, version="1.2", kind="inspect", inspection=True),
            external(tmp_path, version="1.1", kind="invalid", inspection=True),
        ],
    )
    try:
        assert set(registry.instances) == {"legacy", "older", "inspect"}
        assert "invalid" in registry.errors
        old = registry.get("legacy").provider
        newer = registry.get("inspect").provider
        assert ProviderContext("old", {}, old.http, logging.getLogger("test")).debrid is None
        assert old.context.debrid is newer.context.debrid is None
        assert len(await old.search(SearchQuery(text="Fixture"))) == 1
        assert (await newer.search(SearchQuery(text="Fixture"))).status == "partial"
    finally:
        await registry.close()


async def test_engine_offline_inspection_precedes_size_filter(bridge_factory, tmp_path):
    from conftest import make_settings

    directory = make_settings(tmp_path).config_dir
    bridge = await bridge_factory(
        [
            external(directory, version="1.2", kind="inspect", inspection=True),
            external(directory, version="1.1", kind="legacy"),
        ]
    )
    services = bridge.services
    provider = services.registry.get("inspect").provider
    q = SearchQuery(text="Fixture")
    # Default production wiring is intentionally absent.
    first = await services.engine.search(Profile(), q, refresh=True)
    assert first.partial

    async def backend(_source):
        return ready()

    # Inject a stable façade once in the test registry; no mutation per search.
    binding = InspectionBinding()
    provider.context.debrid = binding.inspector
    try:
        async with binding.use(session(backend)):
            result = await services.engine.search(Profile(), q, refresh=True)
            assert not result.partial
            assert any(
                member.release.size == 4096 for group in result.groups for member in group.members
            )
            filtered = await services.engine.search(Profile(max_size_gb=0.000001), q, refresh=True)
            assert all(
                member.release.provider != "inspect"
                for group in filtered.groups
                for member in group.members
            )
            assert any(
                member.release.provider == "legacy"
                for group in filtered.groups
                for member in group.members
            )
        assert (await binding.inspector.inspect(source(), intent="search")).state == "disabled"
    finally:
        provider.context.debrid = None


async def test_rate_limit_stops_queued_calls():
    calls = []

    async def backend(ref):
        calls.append(ref.origin_ref)
        await asyncio.sleep(0.01)
        return Inspection(state="rate_limited", retry_after=10, http_status=429)

    inspector = session(backend, concurrency=1)
    results = await asyncio.gather(
        *(inspector.inspect(source(i), intent="search") for i in range(5))
    )
    assert all(result.state == "rate_limited" for result in results)
    assert len(calls) == 1
    await inspector.close()


async def test_context_binding_isolates_two_concurrent_operations():
    binding = InspectionBinding()
    other_instance = InspectionBinding()
    both_entered = asyncio.Event()
    entered = 0

    async def run(state):
        nonlocal entered

        async def backend(_ref):
            nonlocal entered
            entered += 1
            if entered == 2:
                both_entered.set()
            await both_entered.wait()
            return Inspection(state=state)

        async with binding.use(session(backend)):
            assert (
                await other_instance.inspector.inspect(source(), intent="search")
            ).state == "disabled"
            return await binding.inspector.inspect(source(), intent="search")

    results = await asyncio.gather(run("unsupported_host"), run("authentication_required"))
    assert [r.state for r in results] == ["unsupported_host", "authentication_required"]
    assert (await binding.inspector.inspect(source(), intent="search")).state == "disabled"


async def test_binding_revokes_inherited_context_and_prevents_reuse():
    binding = InspectionBinding()
    resume = asyncio.Event()
    calls = []

    async def backend(ref):
        calls.append(ref)
        return ready()

    async def late():
        await resume.wait()
        return await binding.inspector.inspect(source(), intent="search")

    lease = session(backend)
    async with binding.use(lease):
        pending = asyncio.create_task(late())
        with pytest.raises(RuntimeError):
            async with binding.use(session(backend)):
                pass
    resume.set()
    assert (await pending).state == "denied"
    assert not calls
    with pytest.raises(RuntimeError):
        async with binding.use(lease):
            pass
