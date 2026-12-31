"""AUD-05 (versions du SDK), AUD-06 (session dérivée), AUD-07 (identité des
hébergeurs) et AUD-11 (option retirée)."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from conftest import catalog_provider, start_server
from ddl_bridge.net.http import MAX_IDLE_HOSTS, DomainLimiter, SafeHttp, TooManyRedirects
from ddl_bridge.net.safety import BlockedDestination, HostPolicy
from ddl_bridge.resolve.hosts import HosterDirectory, rdt_key
from ddl_bridge.sdk import SDK_VERSION, ProviderManifest
from test_rdt import release

# -- AUD-05 -----------------------------------------------------------------


def manifest(**changes) -> ProviderManifest:
    return ProviderManifest.model_validate(
        {"sdk_version": "1.0", "id": "essai", "name": "Essai", "version": "1.0.0", **changes}
    )


@pytest.mark.parametrize("version", ["1.0", "1.1", "1.2", "1.3", "2.0", "1.0.7", "1.2.0", "2.0.1"])
def test_supported_sdk_versions(version):
    assert manifest(sdk_version=version).sdk_version == version


@pytest.mark.parametrize(
    "version",
    [
        *("1", "1.", ".1", "1.x", "1.1.x", "1.1.0.0", "1.01", "01.1"),
        # 2.0 est la version courante ; les mineures suivantes restent refusées.
        *(" 1.1", "1.1 ", "1.1-beta", "", "1.4", "1.99", "2.1", "3.0", "0.9", "10.1"),
    ],
)
def test_refused_sdk_versions(version):
    with pytest.raises(ValidationError):
        manifest(sdk_version=version)


def test_unquoted_yaml_number_is_refused():
    with pytest.raises(ValidationError):
        manifest(sdk_version=1.1)


def test_outputs_default_to_both_and_need_sdk_1_2():
    assert SDK_VERSION == "2.0"
    assert manifest().outputs == {"stream", "download"}
    assert manifest(capabilities=["search", "links"]).outputs == {"stream", "download"}
    only = manifest(sdk_version="1.2", capabilities=["search", "links", "stream"])
    assert only.outputs == {"stream"}
    with pytest.raises(ValidationError):
        manifest(sdk_version="1.1", capabilities=["search", "links", "download"])


# -- AUD-06 -----------------------------------------------------------------


async def test_derived_session_keeps_limits_and_policy():
    from http.server import BaseHTTPRequestHandler

    calls: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append(self.path)
            if self.path.startswith("/loop"):
                self.send_response(302)
                self.send_header("Location", f"/loop?{len(calls)}")
            else:
                self.send_response(503)
                self.send_header("Set-Cookie", "a=b; path=/")
            self.send_header("Content-Length", "0")
            self.end_headers()

    server, url = start_server(Handler)
    parent = SafeHttp(
        HostPolicy(("127.0.0.1",), frozenset({"127.0.0.1"})),
        timeout=1.5,
        max_redirects=1,
        max_attempts=1,
    )
    try:
        session = parent.session_for_origin(url)
        assert (session.max_redirects, session.max_attempts) == (1, 1)
        assert session._client.timeout == parent._client.timeout
        assert session.policy is parent.policy and session.limiter is parent.limiter
        assert (await session.get(f"{url}/busy")).status == 503
        assert calls == ["/busy"]  # aucune reprise : la limite est héritée
        calls.clear()
        with pytest.raises(TooManyRedirects):
            await session.get(f"{url}/loop")
        assert len(calls) == 2
        assert list(parent._client.cookies.jar) == []  # cookies séparés
        with pytest.raises(BlockedDestination):
            await session.get("http://autre.invalid/")
    finally:
        await parent.close()
        server.shutdown()
        server.server_close()


async def test_idle_domains_are_forgotten():
    limiter = DomainLimiter(2)
    held = limiter.semaphore("occupe")
    await held.acquire()
    limiter.pause("en-pause", 60)
    limiter.pause("pause-finie", 0)
    for number in range(MAX_IDLE_HOSTS * 2):
        limiter.semaphore(f"h{number}")
        if number % 100 == 0:
            await asyncio.sleep(0)
    assert len(limiter._semaphores) <= MAX_IDLE_HOSTS
    assert limiter.semaphore("occupe") is held
    assert "en-pause" in limiter._cooldown and "pause-finie" not in limiter._cooldown


# -- AUD-07 -----------------------------------------------------------------


def test_unrelated_sites_are_not_confused():
    directory = HosterDirectory()
    pairs = [
        ("https://premier.co.uk/f", "https://second.co.uk/f"),
        ("https://premier.com.br/f", "https://second.com.br/f"),
        ("https://rg.example/f", "https://rapidgator.net/f"),
        ("https://ddl.example.org/f", "https://ddl.to/f"),
        ("http://10.1.2.3/f", "http://10.9.2.3/f"),
    ]
    for first, second in pairs:
        assert directory.identity(first) != directory.identity(second), first


def test_known_aliases_and_discovered_domains():
    directory = HosterDirectory(
        [
            ("1fichier", ["1fichier.com", "megadl.fr"]),
            ("rapidgator", ["rapidgator.net", "rg.to"]),
            ("a", ["partage.example"]),
            ("b", ["partage.example"]),
        ]
    )
    assert directory.identity("https://megadl.fr/x") == "1fichier"
    assert directory.identity("https://www.1fichier.com/x") == "1fichier"
    assert directory.identity("https://rg.to/x") == "rapidgator"
    # Domaine revendiqué deux fois : attribué à personne.
    assert directory.identity("https://partage.example/x") == "partage.example"
    assert HosterDirectory().identity("https://rg.to/x") == "rapidgator.net"


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://rapidgator.net/file/1", "rapidgator"),
        ("https://rg.to/file/1", "rapidgator"),
        ("https://nitro.download/view/1", "nitroflare"),
        ("https://ddl.to/1", "ddownload"),
        ("https://s1.turbobit.net/1", "turbobit"),
        ("https://premier.co.uk/1", "co"),  # comme RDT, même si c'est grossier
    ],
)
def test_rdt_key_matches_the_official_client(url, key):
    assert rdt_key(url) == key


def test_packages_rdt_would_merge_are_never_both_sent():
    directory = HosterDirectory()
    assert directory.keys("https://premier.co.uk/a") & directory.keys("https://second.co.uk/a")
    assert not directory.keys("https://rapidgator.net/a") & directory.keys("https://ddl.to/a")


# -- AUD-11 -----------------------------------------------------------------


async def test_retired_option_no_longer_invalidates_interactions(bridge_factory, tmp_path):
    entry = catalog_provider(tmp_path, [release()], interaction_browser_hosts=["challenge.example"])
    bridge = await bridge_factory([entry])
    services = bridge.services
    instance = services.registry.get("catalogue")
    current = services.interaction_fingerprint(instance, "default")
    instance.declared["interaction_browser_hosts"] = ["autre.example"]
    assert services.interaction_fingerprint(instance, "default") == current
    del instance.declared["interaction_browser_hosts"]
    assert services.interaction_fingerprint(instance, "default") == current
