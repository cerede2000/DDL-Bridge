"""Découverte des capacités de RDT Client : natif, compatible, et pannes."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from conftest import make_settings
from ddl_bridge.integrations.capabilities import (
    CapabilityService,
    download_policy,
)
from ddl_bridge.integrations.debrid_hosts import (
    DiscoveryError,
    PublicHosterLists,
    parse_alldebrid,
    parse_debridlink,
    parse_realdebrid,
    parse_torbox,
)
from ddl_bridge.integrations.rdt import RdtClient
from test_rdt import LINK, catalog_provider, grab, process, rdt_settings, release

NATIVE = "/Api/Capabilities/DirectDownloads"
PROFILE = "/Api/Settings/Profile"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
async def service(rdt, clock):
    client = RdtClient(rdt.url, "bridge", "secret-rdt", timeout=2)
    public = PublicHosterLists({"alldebrid": rdt.url, "torbox": rdt.url}, timeout=2)
    found = CapabilityService(client, public, clock=clock, lists_ttl=0)
    yield found
    await found.close()
    await client.close()


def settings(tmp_path, **declared):
    values = {"rdt_supported_hosters": None, **declared}
    built = make_settings(tmp_path, **{k: v for k, v in values.items() if v is not None})
    if values["rdt_supported_hosters"] is None:  # défaut du bridge, non écrit
        built.model_fields_set.discard("rdt_supported_hosters")
    return built


def native(**overrides) -> dict:
    return {
        "provider": "AllDebrid",
        "directDownloadsSupported": True,
        "status": "available",
        "accountSpecific": True,
        "hosters": [
            {
                "name": "rapidgator",
                "type": "premium",
                "domains": ["rapidgator.net", "rg.to"],
                "status": "available",
                "operational": True,
                "accountAccessible": None,
                "quotaSufficient": None,
            },
            {"name": "1fichier", "domains": ["1fichier.com"], "status": "unavailable"},
            {"name": "turbobit", "domains": ["turbobit.net"], "status": "quota_exceeded"},
        ],
        "unassignedDomains": ["mega.nz"],
        **overrides,
    }


async def test_compatible_mode_reads_the_active_debrid(service, rdt, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    found = await service.refresh()
    assert (found.mode, found.provider, found.status, found.ddl) == (
        "compatible",
        "alldebrid",
        "available",
        True,
    )
    assert found.rdt_version == "v2.0.150" and "rg.to" in found.domains
    # Une liste publique ne dit rien du compte : inconnu, jamais « oui ».
    assert {h.accessible for h in found.listing.hosters} == {None}
    policy = download_policy(found, settings(tmp_path))
    assert policy.allowed and policy.origin == "rdt"
    assert policy.verdict("https://rg.to/file/1") == ("", False)
    assert policy.verdict("https://fikper.com/x")[0] == "hebergeur_non_pris_en_charge"
    assert "compte-secret" not in caplog.text and "compte-secret" not in repr(found)


async def test_native_mode_keeps_availability_and_quotas(service, rdt, tmp_path):
    rdt.capabilities = native()
    found = await service.refresh()
    assert (found.mode, found.status) == ("native", "available")
    assert f"GET {PROFILE}" not in rdt.calls
    policy = download_policy(found, settings(tmp_path))
    assert policy.verdict("https://rapidgator.net/f") == ("", False)
    assert policy.verdict("https://mega.nz/f") == ("", False)
    assert policy.verdict("https://1fichier.com/?a") == ("hebergeur_indisponible", True)
    assert policy.verdict("https://turbobit.net/a") == ("quota_hebergeur_atteint", True)


@pytest.mark.parametrize(
    ("status", "body", "headers", "expected"),
    [
        (401, b"", {}, "rdt_auth_failed"),
        (403, b"", {}, "rdt_forbidden"),
        (429, b"", {"Retry-After": "120"}, "rate_limited"),
        (500, b"boom", {}, "rdt_unreachable"),
        (200, b"<html>login</html>", {}, "invalid_response"),
        (200, b"[]", {}, "invalid_response"),
        (200, b'{"provider": "AllDebrid", "status": "available"}', {}, "invalid_response"),
    ],
)
async def test_only_a_404_means_the_api_is_absent(
    service, rdt, clock, tmp_path, status, body, headers, expected
):
    rdt.replies[NATIVE] = (status, body, headers)
    found = await service.refresh()
    assert found.status == expected and found.provider is None
    assert f"GET {PROFILE}" not in rdt.calls
    policy = download_policy(found, settings(tmp_path))
    assert (policy.allowed, policy.reason) == (False, "capacites_rdt_inconnues")


async def test_a_wrong_password_is_an_authentication_failure(service, rdt):
    rdt.password = "autre"
    assert (await service.refresh()).status == "rdt_auth_failed"


async def test_retry_after_is_respected(service, rdt, clock):
    rdt.replies[NATIVE] = (429, b"", {"Retry-After": "120"})
    await service.ensure()
    before = len(rdt.calls)
    clock.now += 119
    await service.ensure()
    assert len(rdt.calls) == before
    assert service.current().status == "rate_limited"
    rdt.replies.clear()
    clock.now += 2
    service.client.http.limiter._cooldown.clear()  # la pause réseau, elle, est réelle
    assert (await service.ensure()).status == "available"


async def test_an_absent_native_api_is_asked_rarely_and_after_an_update(service, rdt, clock):
    await service.refresh()
    first = rdt.calls.count(f"GET {NATIVE}")
    for _ in range(3):
        clock.now += 300
        await service.refresh()
    assert rdt.calls.count(f"GET {NATIVE}") == first
    rdt.version, rdt.capabilities = "v2.0.151", native()  # RDT mis à jour
    assert (await service.refresh()).mode == "native"


async def test_concurrent_demands_share_one_refresh(service, rdt):
    await asyncio.gather(*(service.ensure() for _ in range(12)))
    assert rdt.calls.count(f"GET {PROFILE}") == 1
    assert rdt.calls.count("GET /v4/hosts") == 1 and rdt.logins == 1


async def test_a_failed_refresh_keeps_hosters_but_not_account_facts(service, rdt, clock):
    rdt.capabilities = native()
    rdt.capabilities["hosters"][0]["accountAccessible"] = True
    await service.refresh()
    rdt.replies[NATIVE] = (500, b"", {})
    found = await service.refresh()
    assert found.stale and found.error == "rdt_unreachable" and found.ddl is True
    assert "rapidgator.net" in found.domains
    assert {h.accessible for h in found.listing.hosters} == {None}
    clock.now += service.max_age + 1
    assert service.current().status == "expired" and not service.current().domains


async def test_a_new_debrid_never_inherits_the_previous_hosters(service, rdt, tmp_path):
    await service.refresh()
    rdt.provider = "TorBox"  # sa liste publique n'est pas servie par ce double
    found = await service.refresh()
    assert found.provider == "torbox" and not found.domains
    assert found.status == "provider_unavailable"
    policy = download_policy(found, settings(tmp_path))
    assert (policy.allowed, policy.reason) == (False, "hebergeurs_inconnus")


async def test_a_refused_debrid_account_drops_the_hosters(service, rdt, tmp_path):
    rdt.capabilities = native()
    await service.refresh()
    rdt.capabilities = native(status="authentication_failed", hosters=[])
    found = await service.refresh()
    assert not found.domains
    policy = download_policy(found, settings(tmp_path))
    assert (policy.allowed, policy.reason) == (False, "compte_debrideur_refuse")


@pytest.mark.parametrize(
    ("provider", "version", "status", "ddl"),
    [
        ("Premiumize", "v2.0.150", "unsupported", False),
        ("HIGHWAY", "v2.0.150", "unsupported", False),
        ("TorBox", "v2.0.147", "unsupported", False),
        ("DebridLink", "v2.0.149", "unsupported", False),
        ("AllDebrid", "v2.0.146", "unsupported", False),
        ("TorBox", "", "provider_unavailable", None),
        ("Nouveau", "v2.0.150", "unknown", None),
    ],
)
async def test_direct_download_support_follows_debrid_and_version(
    service, rdt, tmp_path, provider, version, status, ddl
):
    rdt.provider, rdt.version = provider, version
    found = await service.refresh()
    assert (found.status, found.ddl) == (status, ddl)
    assert not download_policy(found, settings(tmp_path)).allowed


def test_declared_settings_only_speak_when_written_and_compatible(tmp_path):
    from ddl_bridge.integrations.capabilities import Capabilities

    unknown = Capabilities(status="rdt_unreachable")
    assert not download_policy(unknown, settings(tmp_path)).allowed
    written = settings(tmp_path, rdt_supported_hosters=("fikper.com",))
    assert download_policy(unknown, written).domains == ("fikper.com",)
    torbox = Capabilities(provider="torbox", status="discovery_unsupported", ddl=True)
    assert download_policy(torbox, written).allowed
    other = settings(
        tmp_path, rdt_supported_hosters=("fikper.com",), rdt_debrid_provider="alldebrid"
    )
    assert not download_policy(torbox, other).allowed
    # Découverte désactivée : le comportement d'avant, à l'identique.
    legacy = download_policy(None, settings(tmp_path))
    assert legacy.allowed and legacy.origin == "declared" and "1fichier.com" in legacy.domains


def test_public_lists_are_validated():
    hosts = {"rapidgator.net": {"id": "rg", "name": "Rapidgator"}, "bad": {}}
    listing = parse_realdebrid(hosts, ["rg.to", "rapidgator.net", "not a domain"])
    assert [h.name for h in listing.hosters] == ["Rapidgator"]
    assert listing.unassigned == ("rg.to",)
    torbox = parse_torbox(
        {
            "success": True,
            "data": [
                {"name": "Video", "type": "stream", "domains": ["video.example"]},
                {"name": "Files", "type": "hoster", "domains": ["files.example"], "status": False},
            ],
        }
    )
    assert [(h.name, h.operational) for h in torbox.hosters] == [("Files", False)]
    link = parse_debridlink({"success": True, "value": [{"name": "F", "domains": ["f.example"]}]})
    assert link.hosters[0].operational is None and link.hosters[0].status == "unknown"
    with pytest.raises(DiscoveryError, match="discovery_unsupported"):
        parse_debridlink({"success": False, "error": "badToken"})
    for broken in ({}, {"status": "error"}, {"status": "success", "data": {"hosts": {}}}, []):
        with pytest.raises(DiscoveryError, match="invalid_response"):
            parse_alldebrid(broken)


# -- de la recherche à la livraison ----------------------------------------


def providers(tmp_path, *releases):
    return [catalog_provider(tmp_path, list(releases))]


async def test_delivery_follows_the_discovered_hosters(bridge_factory, tmp_path, rdt):
    rdt.hosts = {"rapidgator": {"domains": ["rapidgator.net"], "status": True}}
    other = release("2", "Autre.Film.2020.FRENCH.1080p.WEB.x264-X", [{"url": LINK}])
    other["imdb_id"] = "tt0000002"
    wanted = release(links=[{"url": "https://rapidgator.net/file/abc/film.mkv.html"}])
    bridge = await bridge_factory(
        providers(tmp_path, wanted, other), **rdt_settings(rdt, rdt_poll_seconds=60)
    )
    nzb = await grab(bridge)
    rdt.add_file(nzb)
    assert await process(bridge) == "submitted"
    assert rdt.link_posts[0]["links"].startswith("https://rapidgator.net/")
    # 1fichier n'est pas pris en charge par ce débrideur : rien à proposer.
    assert await bridge.items(t="movie", imdbid="tt0000002") == []
    admin = await bridge.client.get("/admin/api/rdt", headers={"X-Api-Key": "admin-key"})
    shown = admin.json()["capabilities"]
    assert (shown["debrid"], shown["mode"], shown["status"]) == (
        "alldebrid",
        "compatible",
        "available",
    )
    assert shown["policy"]["allowed"] and "compte-secret" not in admin.text
    assert "secret-rdt" not in admin.text


async def test_unsupported_debrid_keeps_search_but_refuses_the_grab(bridge_factory, tmp_path, rdt):
    rdt.provider = "Premiumize"
    bridge = await bridge_factory(providers(tmp_path, release()), **rdt_settings(rdt))
    (item,) = await bridge.items(t="movie", imdbid="tt0000001")
    response = await bridge.nzb(item)
    assert response.status_code == 503 and "no DDL support" in response.text
    assert not rdt.link_posts and not bridge.services.delivery.list()


async def test_unreachable_rdt_is_not_an_empty_search(bridge_factory, tmp_path, rdt):
    rdt.replies[NATIVE] = (500, b"", {})
    bridge = await bridge_factory(providers(tmp_path, release()), **rdt_settings(rdt))
    bridge.services.settings.model_fields_set.difference_update(
        {"rdt_supported_hosters", "rdt_debrid_provider"}
    )
    (item,) = await bridge.items(t="movie", imdbid="tt0000001")
    response = await bridge.nzb(item)
    assert response.status_code == 503 and "capabilities unknown" in response.text


async def test_discovery_off_asks_rdt_nothing(bridge_factory, tmp_path, rdt):
    bridge = await bridge_factory(
        providers(tmp_path, release()), **rdt_settings(rdt, rdt_discovery="off")
    )
    await grab(bridge)
    assert bridge.services.capabilities is None
    assert not [c for c in rdt.calls if "Capabilities" in c or "Profile" in c]


async def test_the_native_answer_is_never_cached_across_debrids(bridge_factory, tmp_path, rdt):
    rdt.capabilities = native()
    bridge = await bridge_factory(providers(tmp_path, release()), **rdt_settings(rdt))
    await bridge.services.capabilities.refresh()
    first = bridge.services.resolver.hosters_key
    rdt.capabilities = native(
        provider="TorBox",
        hosters=[{"name": "x", "domains": ["files.example"], "status": "available"}],
        unassignedDomains=[],
    )
    await bridge.services.capabilities.refresh()
    assert bridge.services.resolver.hosters_key != first
    assert "files.example" in bridge.services.resolver.hosters
    assert "mega.nz" not in bridge.services.resolver.hosters
    assert not json.dumps(bridge.services.known_download_policy().domains).count("mega.nz")
