"""Indexing and search against the real Compose database, with stand-in models."""

import asyncio
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from ada_llm.api import search as search_api
from ada_llm.config import get_settings
from ada_llm.ingest.pipeline import ingest
from ada_llm.ingest.store import Source, find_tenant
from ada_llm.main import create_app
from ada_llm.migrate import migrate
from ada_llm.retrieval.chunking import Strategy
from ada_llm.retrieval.index import index_catalogue
from ada_llm.retrieval.models import HashingEmbedder, OverlapReranker
from ada_llm.retrieval.search import SearchConfig, search
from helpers import ROW, api_key_header, make_csv

pytestmark = pytest.mark.integration

DSN = get_settings().database_url
EMBEDDER = HashingEmbedder(384)
STRATEGY = Strategy("test-s200", max_chars=200, overlap_chars=40)
CONFIG = SearchConfig(strategy=STRATEGY.name)

TITLES = {
    "1": ("Iron Garden", "A lonely robot tends a greenhouse on Mars and learns to grow roses."),
    "2": ("Tax Season", "An accountant uncovers fraud inside a small town bakery."),
    "3": (
        "Deep Signal",
        "Divers find a submarine wreck. "
        + "The ocean is dark and cold. " * 30
        + "In the end the captain Zebulon Quark reveals the hidden treasure map.",
    ),
}


def catalogue(extra: dict[str, tuple[str, str]] | None = None) -> bytes:
    titles = {**TITLES, **(extra or {})}
    return make_csv(
        [{**ROW, "source_id": key, "title": t, "description": d} for key, (t, d) in titles.items()]
    )


def run(work):
    async def scoped():
        async with await psycopg.AsyncConnection.connect(DSN) as conn:
            return await work(conn)

    return asyncio.run(scoped())


def load(tenant: str, data: bytes) -> None:
    run(lambda conn: ingest(conn, Source(tenant, "csv", "memory.csv", True), data))


def index(tenant: str):
    async def work(conn):
        tenant_id = await find_tenant(conn, tenant)
        await conn.commit()
        return await index_catalogue(conn, EMBEDDER, STRATEGY, tenant_id=tenant_id, batch_items=2)

    return run(work)


def find(tenant: str, query: str, **options):
    async def work(conn):
        tenant_id = await find_tenant(conn, tenant)
        await conn.commit()
        return await search(conn, tenant_id, query, embedder=EMBEDDER, config=CONFIG, **options)

    return run(work)


@pytest.fixture(scope="module", autouse=True)
def _schema() -> None:
    migrate(DSN)


@pytest.fixture
def tenant() -> Iterator[str]:
    slug = f"test-{uuid.uuid4().hex[:12]}"
    yield slug
    with psycopg.connect(DSN) as conn:
        conn.execute("DELETE FROM tenants WHERE slug = %s", (slug,))


def test_index_is_idempotent_and_follows_changes(tenant):
    load(tenant, catalogue())
    first = index(tenant)
    assert first.items == 3
    assert first.chunks > 3  # the long plot is split
    assert index(tenant).items == 0

    load(tenant, catalogue({"2": ("Tax Season", "An accountant opens a pottery studio.")}))
    changed = index(tenant)
    assert (changed.items, changed.chunks) == (1, 1)
    assert find(tenant, "pottery studio", mode="fts")[0].source_id == "2"
    assert find(tenant, "bakery fraud", mode="fts") == []


def test_each_method_finds_the_right_title(tenant):
    load(tenant, catalogue())
    index(tenant)
    for mode in ("vector", "fts", "hybrid"):
        hits = find(tenant, "robot grows roses in a greenhouse", mode=mode)
        assert hits[0].source_id == "1", mode
        assert hits[0].title == "Iron Garden"
    hybrid = find(tenant, "robot grows roses in a greenhouse")
    assert set(hybrid[0].ranks) == {"vector", "fts"}


def test_a_fact_from_the_end_of_a_long_plot_is_found(tenant):
    load(tenant, catalogue())
    index(tenant)
    hits = find(tenant, "Zebulon Quark treasure map", mode="fts")
    assert hits[0].source_id == "3"
    assert hits[0].chunk_index > 0
    assert hits[0].text.startswith("Deep Signal")


def test_one_hit_per_title_and_reranker_reorders(tenant):
    load(tenant, catalogue())
    index(tenant)
    hits = find(tenant, "the ocean is dark and cold", top_k=10)
    assert len({hit.source_id for hit in hits}) == len(hits)
    reranked = find(tenant, "accountant bakery fraud", reranker=OverlapReranker(), top_k=3)
    assert reranked[0].source_id == "2"
    assert reranked[0].score == 3.0


def test_search_never_crosses_tenants(tenant):
    other = f"test-{uuid.uuid4().hex[:12]}"
    try:
        load(tenant, catalogue())
        load(other, catalogue({"9": ("Secret Robot", "A robot grows roses in a greenhouse.")}))
        index(tenant)
        index(other)
        for mode in ("vector", "fts", "hybrid"):
            ids = {hit.source_id for hit in find(tenant, "robot roses greenhouse", mode=mode)}
            assert "9" not in ids, mode
            assert len(find(tenant, "robot roses greenhouse", mode=mode, top_k=20)) <= 3
    finally:
        with psycopg.connect(DSN) as conn:
            conn.execute("DELETE FROM tenants WHERE slug = %s", (other,))


def test_odd_queries_do_not_break_full_text_search(tenant):
    load(tenant, catalogue())
    index(tenant)
    for query in ("the and of", "robot's & (roses) | 'quote' !", ":*", "ROBOT"):
        find(tenant, query, mode="fts")
    assert find(tenant, "the and of", mode="fts") == []


def test_search_endpoint(tenant):
    load(tenant, catalogue())
    index(tenant)
    app = create_app()
    app.dependency_overrides[search_api.embedder] = lambda: EMBEDDER
    app.dependency_overrides[search_api.reranker] = OverlapReranker
    app.dependency_overrides[search_api.config] = lambda: CONFIG
    client = TestClient(app, headers=api_key_header(tenant))

    body = {"query": "robot grows roses in a greenhouse", "top_k": 2}
    response = client.post("/v1/search", json=body)
    assert response.status_code == 200, response.text
    hits = response.json()["hits"]
    assert hits[0]["source_id"] == "1"
    assert hits[0]["title"] == "Iron Garden"
    assert hits[0]["source_url"].startswith("https://")
    assert len(hits) <= 2

    plain = client.post("/v1/search", json={**body, "mode": "fts", "rerank": False})
    assert set(plain.json()["hits"][0]["ranks"]) == {"fts"}

    assert response.json()["tenant"] == tenant
    other = client.post("/v1/search", json={**body, "tenant": "someone-else"})
    assert other.status_code == 403
    assert client.post("/v1/search", json={"query": ""}).status_code == 422
    anonymous = TestClient(app).post("/v1/search", json=body)
    assert anonymous.status_code == 401
    assert anonymous.headers["www-authenticate"] == "Bearer"
    assert client.post("/v1/search", json={**body, "top_k": 500}).status_code == 422
