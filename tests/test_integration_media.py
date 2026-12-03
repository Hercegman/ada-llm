"""Enriched media in the real Compose database: load, reload, scene search, isolation."""

import asyncio
import uuid

import psycopg
import pytest

from ada_llm.config import get_settings
from ada_llm.ingest.store import ensure_tenant
from ada_llm.media.sources import MediaSource
from ada_llm.media.store import load_asset, search_scenes
from ada_llm.migrate import migrate
from ada_llm.retrieval.models import HashingEmbedder

pytestmark = pytest.mark.integration

DSN = get_settings().database_url
EMBEDDER = HashingEmbedder(384)
SOURCE = MediaSource("film", "Steel Rain", "en", "https://example.org", "u", "CC BY", "credit")


def data(scenes: list[tuple[float, float, str, str]]) -> dict:
    return {
        "probe": {"duration_s": 600.0},
        "asr": {
            "language": "en",
            "segments": [{"start": a, "end": b, "text": t} for a, b, t, _ in scenes],
        },
        "chapters": [{"start": 0.0, "end": 600.0, "title": "All", "summary": "Everything."}],
        "summary": {"summary": "A film about robots.", "keywords": ["robots"]},
        "scenes": [{"start": a, "end": b, "text": t, "chapter": c} for a, b, t, c in scenes],
    }


def run(work):
    async def scoped():
        async with await psycopg.AsyncConnection.connect(DSN) as conn:
            return await work(conn)

    return asyncio.run(scoped())


@pytest.fixture(scope="module", autouse=True)
def schema():
    migrate(DSN)


def tenant() -> int:
    slug = f"media-{uuid.uuid4().hex[:8]}"

    async def work(conn):
        tenant_id = await ensure_tenant(conn, slug)
        await conn.commit()
        return tenant_id

    return run(work)


def load(tenant_id: int, scenes) -> int:
    async def work(conn):
        asset = await load_asset(
            conn,
            tenant_id,
            SOURCE,
            sha256="x",
            data=data(scenes),
            stage_keys={},
            embedder=EMBEDDER,
        )
        await conn.commit()
        return asset

    return run(work)


def find(tenant_id: int, query: str):
    return run(lambda conn: search_scenes(conn, tenant_id, query, embedder=EMBEDDER, top_k=3))


def test_scene_search_returns_the_time_range_that_matches():
    tenant_id = tenant()
    load(
        tenant_id,
        [
            (0.0, 40.0, "We open on a bridge in Amsterdam at night.", "Opening"),
            (40.0, 90.0, "The giant robot attacks the old church tower.", "The attack"),
            (90.0, 130.0, "Celia and Thom talk about memory and regret.", "Reunion"),
        ],
    )
    hits = find(tenant_id, "robot attacks church")
    assert hits[0].start_s == 40.0 and hits[0].chapter == "The attack"
    assert hits[0].title == "Steel Rain"


def test_reloading_replaces_the_old_version_entirely():
    tenant_id = tenant()
    first = load(tenant_id, [(0.0, 30.0, "old words about dragons", "Old")])
    second = load(tenant_id, [(0.0, 30.0, "new words about submarines", "New")])
    assert first == second
    assert all("dragons" not in hit.text for hit in find(tenant_id, "dragons"))
    count = run(lambda conn: _count(conn, second))
    assert count == 1


async def _count(conn, asset_id: int) -> int:
    cur = await conn.execute("SELECT count(*) FROM media_scenes WHERE asset_id = %s", (asset_id,))
    return (await cur.fetchone())[0]


def test_tenants_never_see_each_others_scenes():
    owner, other = tenant(), tenant()
    load(owner, [(0.0, 30.0, "a secret scene about volcanoes", "Volcano")])
    assert find(other, "volcanoes") == []  # vector search too: the scope is the tenant
