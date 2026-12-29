"""Recette synthétique : aucune connexion à un fournisseur réel."""

from __future__ import annotations

import asyncio
import time

import pytest
from pydantic import ValidationError

from conftest import catalog_provider
from ddl_bridge.profiles import Profile
from ddl_bridge.providers.registry import InstanceConfig
from ddl_bridge.sdk import InteractionRequired, InteractionSignal, MediaType, Release
from ddl_bridge.search.equivalence import equivalent
from test_rdt import grab, only, rdt_settings, release

KEY = {"X-Api-Key": "admin-key"}
SIGNAL = InteractionSignal(stage="login", reason="human_verification", http_status=422)


def blocked(*args):
    raise AssertionError("appel synchrone inattendu")


async def test_before_search_and_official_page(bridge_factory, tmp_path, monkeypatch):
    cfg = catalog_provider(
        tmp_path,
        [release()],
        domains=["example.test"],
        interaction_url="https://example.test/account",
    )
    b = await bridge_factory([cfg])
    instance = b.services.registry.get("catalogue")
    original = instance.provider.search
    successful = False
    seen = []

    async def search(query):
        if not successful:
            raise InteractionRequired(SIGNAL)
        return await original(query)

    async def resume(query, request):
        seen.append((query, request))
        return await search(query)

    async def resolve_host(*args):
        return ["93.184.216.34"]

    monkeypatch.setattr("ddl_bridge.net.safety.resolve_host", resolve_host)
    monkeypatch.setattr(instance.provider, "search", search)
    monkeypatch.setattr(instance.provider, "resume_search", resume)
    assert await b.items(t="movie", q="Film") == []
    [row] = b.services.interactions.list()
    assert row["kind"] == "search"
    assert not b.services.delivery.list()
    data = {"id": row["id"], "generation": row["generation"]}
    assert (await b.client.post("/admin/api/interactions/open", json=data)).status_code == 401
    opened = await b.client.post("/admin/api/interactions/open", json=data, headers=KEY)
    assert opened.status_code == 200 and opened.json()["url"] == cfg["interaction_url"]
    assert (
        await b.client.post("/admin/api/interactions/open", json=data, headers=KEY)
    ).status_code == 409
    # Page préparée / fermée : aucune reprise implicite.
    assert not seen
    data["generation"] = opened.json()["generation"]
    assert (
        await b.client.post("/admin/api/interactions/resume", json=data, headers=KEY)
    ).status_code == 200
    await b.services.retry_before(row["id"])
    assert len(seen) == 1
    [waiting] = b.services.interactions.list()
    assert waiting["state"] == "waiting"
    successful = True
    data["generation"] = waiting["generation"]
    assert (
        await b.client.post("/admin/api/interactions/resume", json=data, headers=KEY)
    ).status_code == 200
    await asyncio.gather(b.services.retry_before(row["id"]), b.services.retry_before(row["id"]))
    assert len(seen) == 2
    assert b.services.interactions.list() == []
    assert len(await b.items(t="movie", q="Film")) == 1
    assert not b.services.delivery.list()


@pytest.mark.parametrize(
    "url",
    [
        "http://example.test",
        "https://user:pw@example.test",
        "https://example.test/?token=abc",
        "https://example.test/#secret",
        "https://example.test:444",
        "https://example.test/\\bad",
    ],
)
def test_bad_browser_urls(url):
    with pytest.raises(ValidationError):
        InstanceConfig(id="demo", type="json_catalog", interaction_url=url)


async def test_account_lock_and_skip(bridge_factory, tmp_path, monkeypatch):
    b = await bridge_factory([catalog_provider(tmp_path, [release()])])
    i = b.services.registry.get("catalogue")
    fp = b.services.interaction_fingerprint(i, "default")
    for n in ("one", "two"):
        b.services.interactions.record_before(
            kind="search",
            member=n,
            provider=i.id,
            profile="default",
            fingerprint=fp,
            account_scope="same-account",
            signal=SIGNAL,
            title=n,
        )
    a, b_row = b.services.interactions.list()
    q = b.services.interactions
    assert q.open(a["id"], a["generation"], fp)
    assert not q.open(b_row["id"], b_row["generation"], fp)
    assert not q.resume(b_row["id"], b_row["generation"], fp)
    assert q.skip(a["id"], a["generation"] + 1, fp)
    assert q.resume(b_row["id"], b_row["generation"], fp)
    assert q.claim_before(b_row["id"], fp) is not None
    assert q.claim_before(b_row["id"], fp) is None


async def test_before_qualification_never_creates_rdt_task(
    bridge_factory, tmp_path, rdt, monkeypatch
):
    b = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    instance = b.services.registry.get("catalogue")
    original = instance.provider.get_links
    seen = []

    async def interrupted(*args):
        raise InteractionRequired(InteractionSignal(stage="links", reason="session_expired"))

    async def resume(rel, request):
        seen.append((rel.ref, request.id))
        return await original(rel)

    monkeypatch.setattr(instance.provider, "get_links", interrupted)
    monkeypatch.setattr(instance.provider, "resume_interaction", resume)
    assert await b.items(t="movie", q="Film") == []
    [row] = b.services.interactions.list()
    assert row["kind"] == "qualification"
    data = {"id": row["id"], "generation": row["generation"]}
    assert (
        await b.client.post("/admin/api/interactions/resume", json=data, headers=KEY)
    ).status_code == 200
    await b.services.retry_before(row["id"])
    assert seen == [("m1", row["id"])]
    assert not b.services.interactions.list()
    assert not b.services.delivery.list() and not rdt.link_posts


async def test_session_hook_once_and_no_late_delivery(bridge_factory, tmp_path, rdt, monkeypatch):
    b = await bridge_factory([catalog_provider(tmp_path, [release()])], **rdt_settings(rdt))
    rdt.add_file(await grab(b))
    d = b.services.delivery
    post = only(d).post_url
    i = b.services.registry.get("catalogue")
    original = i.provider.get_links
    start, finish = asyncio.Event(), asyncio.Event()

    async def interrupted(*args):
        raise InteractionRequired(SIGNAL)

    async def resume(rel, request):
        assert request.signal == SIGNAL.model_copy(update={"expires_at": request.signal.expires_at})
        start.set()
        await finish.wait()
        return await original(rel)

    monkeypatch.setattr(i.provider, "get_links", interrupted)
    monkeypatch.setattr(i.provider, "resume_interaction", resume)
    assert await d.process(post) == "waiting_user"
    [row] = b.services.interactions.list()
    data = {"id": row["id"], "generation": row["generation"]}
    assert (
        await b.client.post("/admin/api/interactions/resume", json=data, headers=KEY)
    ).status_code == 200
    task = asyncio.create_task(d.process(post))
    await asyncio.wait_for(start.wait(), 2)
    b.services.db.execute(
        "UPDATE interactions SET expires_at=? WHERE id=?", (time.time() - 1, row["id"])
    )
    finish.set()
    assert await task == "waiting_user"
    assert not rdt.link_posts
    assert b.services.interactions.list()[0]["state"] == "expired"


def edition(**extra):
    fields = dict(
        provider="a",
        ref="a",
        name="Film.2020.VFF.1080p.WEB-DL.x264.SDR.AAC-A",
        title="Film",
        type=MediaType.MOVIE,
        year=2020,
        imdb_id="tt0000001",
        imdb_from_source=True,
        resolution="1080p",
        source="WEB-DL",
        video_codec="x264",
        audio_codec="AAC",
        hdr="SDR",
        subtitles=("FR",),
        languages=("VFF",),
        size=5 * 1024**3,
    )
    return Release(**(fields | extra))


@pytest.mark.parametrize(
    "changes",
    [
        {"imdb_id": None},
        {"imdb_from_source": False},
        {"imdb_id": "tt0000002"},
        {"year": None},
        {"year": 2021},
        {"size": 1},
        {"size": None},
        {"resolution": "2160p"},
        {"source": "BluRay"},
        {"video_codec": "x265"},
        {"audio_codec": "EAC3"},
        {"hdr": "HDR10"},
        {"languages": ("VFQ",)},
        {"subtitles": ()},
        {"subtitles": ("EN",)},
        {"type": MediaType.SERIES},
        {"season": 2},
        {"episodes": (3,)},
    ],
)
def test_equivalence_rejects_unknown_incompatible(changes):
    assert not equivalent(edition(), edition(**changes))


def test_equivalence_exact_scope_distinct_release():
    assert not Profile().equivalent_editions
    with pytest.raises(ValidationError):
        Profile(equivalent_editions="yes")
    a = edition(type=MediaType.SERIES, season=2, episodes=(3,))
    assert equivalent(a, a.model_copy(update={"provider": "b", "ref": "b", "size": a.size - 1000}))
    assert not equivalent(a, a.model_copy(update={"episodes": (4,)}))
    assert not equivalent(
        a.model_copy(update={"episodes": ()}), a.model_copy(update={"episodes": ()})
    )


async def test_equivalent_selection_uses_own_guid_and_pagination(bridge_factory, tmp_path):
    a = edition()
    data = []
    for n in range(3):
        data.append(
            release(
                str(n),
                name=f"Film.2020.VFF.1080p.WEB-DL.x264.SDR.AAC-G{n}",
                subtitles=["FR"],
                size=a.size - n * 1000,
            )
        )
    # First ranked edition cannot be downloaded; second and third are distinct.
    data[0]["links"] = []
    data.append(
        release(
            "other", name="Film.2020.VFF.720p.WEB-DL.x264.SDR.AAC-D", subtitles=["FR"], size=1024**3
        )
    )
    b = await bridge_factory([catalog_provider(tmp_path, data)])
    original = await b.items(t="movie", q="Film", limit=20)
    assert len(original) == 3
    b.services.profiles["default"] = Profile(equivalent_editions=True)
    first = await b.items(t="movie", q="Film", limit=1)
    second = await b.items(t="movie", q="Film", limit=1, offset=1)
    assert [i.findtext("guid") for i in first + second] == [
        original[0].findtext("guid"),
        original[2].findtext("guid"),
    ]
    assert first[0].findtext("comments") == original[0].findtext("comments")
