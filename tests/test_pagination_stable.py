"""0.2.2 : pages coupées par le délai, rendues déterministes.

Le délai tombe sur des vérifications choisies, et non selon la vitesse de la
machine : ``verify`` lève alors « délai dépassé », et avec elle toutes les
suivantes de la même demande, comme à l'échéance réelle.
"""

from __future__ import annotations

import asyncio
from xml.etree import ElementTree as ET

import pytest

from conftest import NS, catalog_provider
from ddl_bridge.resolve import schedule

TOTAL = 60


def films(count: int = TOTAL) -> list[dict]:
    return [
        {
            "id": f"f{n:02d}",
            "name": f"Film.2020.FRENCH.1080p.WEB-DL.x264-G{n:02d}",
            "links": [{"url": f"https://1fichier.com/?f{n:02d}"}],
        }
        for n in range(count)
    ]


async def build(bridge_factory, tmp_path, monkeypatch, cuts=()):
    """``cuts`` : numéros des vérifications nouvelles où le délai tombe."""
    bridge = await bridge_factory([catalog_provider(tmp_path, films())])
    monkeypatch.setattr(bridge.services.settings, "qualify_budget_seconds", 3600)
    interrupt(bridge, monkeypatch, cuts)
    return bridge


def interrupt(bridge, monkeypatch, cuts) -> list:
    resolver = bridge.services.resolver
    real_walk, real_verify = schedule.walk, resolver.verify
    calls, planned, expired = [], set(cuts), [False]

    async def walk(*args, **kwargs):
        expired[0] = False  # chaque demande a son délai
        return await real_walk(*args, **kwargs)

    async def verify(member, states, result, *, fresh=False, offline=False):
        if not offline:
            if not expired[0]:
                calls.append(member.id)
                expired[0] = len(calls) in planned
            if expired[0]:
                raise TimeoutError
        await real_verify(member, states, result, fresh=fresh, offline=offline)

    monkeypatch.setattr(schedule, "walk", walk)
    monkeypatch.setattr(resolver, "verify", verify)
    return calls


async def page(bridge, offset: int = 0, limit: int = 20) -> tuple[list[str], int, dict]:
    params = {"apikey": "nzb-key", "t": "movie", "q": "Film", "offset": offset, "limit": limit}
    response = await bridge.client.get("/api", params=params)
    root = ET.fromstring(response.content)
    guids = [item.findtext("guid") for item in root.findall("channel/item")]
    return guids, int(root.find(f"channel/{NS}response").get("total")), dict(response.headers)


async def follow(bridge, limit: int = 20) -> list[str]:
    """Suit l'en-tête de suite ; sans progression, redemande la même page."""
    seen: list[str] = []
    offset = 0
    for _ in range(40):
        guids, total, headers = await page(bridge, offset, limit)
        seen += guids
        assert len(seen) <= total <= TOTAL
        if "x-ddl-next-offset" in headers:
            assert int(headers["x-ddl-next-offset"]) > offset
            offset = int(headers["x-ddl-next-offset"])
        elif headers["x-ddl-qualification-status"] != "timeout":
            assert total == len(seen) and headers["x-ddl-total-exact"] == "true"
            return seen
    raise AssertionError("pagination sans fin")


async def reference(bridge_factory, tmp_path, monkeypatch) -> list[str]:
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    guids, total, _ = await page(bridge, limit=100)
    assert len(guids) == total == TOTAL
    return guids


@pytest.mark.parametrize(
    "cuts", [(), (1,), (1, 2), (8,), (20,), (21,), (1, 9, 10, 33), (15, 16, 17), (59,), (60,)]
)
async def test_nothing_is_lost_or_repeated_whenever_the_delay_falls(
    bridge_factory, tmp_path, monkeypatch, cuts
):
    every = await reference(bridge_factory, tmp_path, monkeypatch)
    bridge = await build(bridge_factory, tmp_path, monkeypatch, cuts)
    for limit in (20, 7):
        assert await follow(bridge, limit) == every


async def test_an_empty_first_page_skips_nothing_for_a_client_counting_by_limit(
    bridge_factory, tmp_path, monkeypatch
):
    every = await reference(bridge_factory, tmp_path, monkeypatch)
    bridge = await build(bridge_factory, tmp_path, monkeypatch, cuts=(1,))
    first, total, headers = await page(bridge)
    assert first == [] and total == TOTAL
    assert "x-ddl-next-offset" not in headers and headers["x-ddl-total-exact"] == "false"
    # Sans suite notée, « offset=20 » sautait les vingt premières versions.
    second, _, _ = await page(bridge, 20)
    assert second == every[:20]
    third, _, _ = await page(bridge, 40)
    assert third == every[20:40]


async def test_a_page_without_progress_does_not_move_a_known_cursor(
    bridge_factory, tmp_path, monkeypatch
):
    every = await reference(bridge_factory, tmp_path, monkeypatch)
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    first, _, _ = await page(bridge)
    assert first == every[:20]
    # Les verdicts connus ne coûtent rien et ne peuvent pas être coupés.
    bridge.services.resolver._links.clear()
    bridge.services.db.execute("DELETE FROM resolutions")
    interrupt(bridge, monkeypatch, cuts=(1,))
    empty, _, _ = await page(bridge)  # la même demande, coupée d'emblée
    assert empty == []
    second, _, _ = await page(bridge, 20)
    assert second == every[20:40]


async def test_repeated_and_simultaneous_searches_agree(bridge_factory, tmp_path, monkeypatch):
    bridge = await build(bridge_factory, tmp_path, monkeypatch)
    first = await asyncio.gather(*(page(bridge) for _ in range(5)))
    second = await asyncio.gather(*(page(bridge, 20) for _ in range(5)))
    third = await asyncio.gather(*(page(bridge, 40) for _ in range(5)))
    for answers in (first, second, third):
        assert len({tuple(guids) for guids, _, _ in answers}) == 1
        assert {total for _, total, _ in answers} == {TOTAL}
    seen = first[0][0] + second[0][0] + third[0][0]
    assert len(set(seen)) == len(seen) == TOTAL
    assert await follow(bridge) == seen
