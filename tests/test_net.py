"""Garde-fous réseau : SSRF, redirections, lectures bornées, limites."""

from __future__ import annotations

import pytest

from ddl_bridge.net.http import (
    FetchError,
    RateLimited,
    ResponseTooLarge,
    SafeHttp,
    TooManyRedirects,
)
from ddl_bridge.net.safety import BlockedDestination, HostPolicy, classify_ip

LOCAL = frozenset({"127.0.0.1"})


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("93.184.216.34", "public"),
        ("2606:2800:220:1:248:1893:25c8:1946", "public"),
        ("10.0.0.1", "private"),
        ("192.168.1.10", "private"),
        ("127.0.0.1", "private"),
        ("::1", "private"),
        ("fd12::1", "private"),
        ("100.64.0.1", "private"),
        ("169.254.169.254", "forbidden"),
        ("::ffff:169.254.169.254", "forbidden"),
        ("64:ff9b::a9fe:a9fe", "forbidden"),
        ("fd00:ec2::254", "forbidden"),
        ("fe80::1%eth0", "forbidden"),
        ("0.0.0.0", "forbidden"),
        ("224.0.0.1", "forbidden"),
        ("::ffff:10.0.0.1", "private"),
        ("2002:0a00:0001::1", "private"),
        ("pas-une-adresse", "forbidden"),
    ],
)
def test_classify_ip(address, expected):
    assert classify_ip(address) == expected


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "gopher://example.org/",
        "http://user:pass@example.org/",
        "http:///chemin",
        "http://example.org:99999/",
    ],
)
def test_url_refused(url):
    with pytest.raises(BlockedDestination):
        HostPolicy().check_url(url)


def test_domain_allowlist():
    policy = HostPolicy(("example.org",))
    assert policy.check_url("https://cdn.example.org/x") == "cdn.example.org"
    for url in ("https://example.org.evil.test/", "https://badexample.org/"):
        with pytest.raises(BlockedDestination):
            policy.check_url(url)
    with pytest.raises(BlockedDestination):
        HostPolicy(()).check_url("https://example.org/")


def test_one_private_address_among_public_ones_is_refused():
    with pytest.raises(BlockedDestination):
        HostPolicy().check_ips("rebind.test", ["93.184.216.34", "127.0.0.1"])


async def test_private_address_blocked_by_the_real_client(media):
    """Prouve que le garde-fou est bien branché sur le client httpx."""
    client = SafeHttp(HostPolicy())
    try:
        with pytest.raises(BlockedDestination):
            await client.get(f"{media}/health")
        with pytest.raises(BlockedDestination):
            await client.get(media.replace("127.0.0.1", "localhost") + "/health")
    finally:
        await client.close()


async def test_redirects(media):
    client = SafeHttp(HostPolicy(None, LOCAL))
    try:
        ok = await client.get(f"{media}/redirect/3")
        assert ok.status == 200
        assert ok.url.endswith("/media/demo.mp4")
        with pytest.raises(TooManyRedirects):
            await client.get(f"{media}/redirect/9")
        with pytest.raises(TooManyRedirects):
            await client.get(f"{media}/loop")
        with pytest.raises(BlockedDestination):
            await client.get(f"{media}/redirect-metadata")
    finally:
        await client.close()


async def test_bounded_reads(media):
    client = SafeHttp(HostPolicy(None, LOCAL))
    try:
        cut = await client.get(f"{media}/media/demo.mp4", max_bytes=100, truncate=True)
        assert len(cut.body) == 100
        assert cut.truncated
        with pytest.raises(ResponseTooLarge):
            await client.get(f"{media}/media/demo.mp4", max_bytes=100)
    finally:
        await client.close()


async def test_retry_after_pauses_the_domain(media):
    client = SafeHttp(HostPolicy(None, LOCAL))
    try:
        assert (await client.get(f"{media}/status/429")).status == 429
        with pytest.raises(RateLimited) as error:
            await client.get(f"{media}/health")
        assert 100 < error.value.retry_after <= 120
    finally:
        await client.close()


async def test_network_error_message_has_no_url():
    client = SafeHttp(HostPolicy(None, LOCAL), max_attempts=1)
    try:
        with pytest.raises(FetchError) as error:
            await client.get("http://127.0.0.1:1/secret?apikey=abc")
        assert "abc" not in str(error.value)
    finally:
        await client.close()
