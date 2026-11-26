"""Catalogue upload through the API against the real database."""

import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from ada_llm.api import ingest as ingest_api
from ada_llm.api import search as search_api
from ada_llm.config import Settings, get_settings
from ada_llm.ingest.__main__ import main as ingest_cli
from ada_llm.main import create_app
from ada_llm.migrate import migrate
from ada_llm.retrieval.models import HashingEmbedder, OverlapReranker
from ada_llm.retrieval.search import SearchConfig
from ada_llm.storage import LocalStore
from helpers import ROW, api_key_header, make_csv

pytestmark = pytest.mark.integration

DSN = get_settings().database_url
EMBEDDER = HashingEmbedder(384)


def rows(count: int, **changes: str) -> list[dict[str, str]]:
    return [
        {**ROW, "source_id": str(n), "title": f"Robot Garden {n}", **changes} for n in range(count)
    ]


@pytest.fixture(scope="module", autouse=True)
def _schema() -> None:
    migrate(DSN)


@pytest.fixture
def tenant() -> Iterator[str]:
    slug = f"test-{uuid.uuid4().hex[:12]}"
    with psycopg.connect(DSN) as conn:
        conn.execute("INSERT INTO tenants (slug, name) VALUES (%s, %s)", (slug, slug))
    yield slug
    with psycopg.connect(DSN) as conn:
        conn.execute("DELETE FROM tenants WHERE slug = %s", (slug,))


def client(tenant: str, uploads: Path, **settings) -> TestClient:
    app = create_app()
    app.dependency_overrides[ingest_api.object_store] = lambda: LocalStore(str(uploads))
    app.dependency_overrides[search_api.embedder] = lambda: EMBEDDER
    app.dependency_overrides[search_api.reranker] = OverlapReranker
    app.dependency_overrides[search_api.config] = lambda: SearchConfig(
        strategy=get_settings().chunk_strategy
    )
    if settings:
        app.dependency_overrides[get_settings] = lambda: Settings(**settings)
    return TestClient(app, headers={**api_key_header(tenant), "Content-Type": "text/csv"})


def count(tenant: str) -> int:
    with psycopg.connect(DSN) as conn:
        return conn.execute(
            "SELECT count(*) FROM catalogue_items i JOIN tenants t ON t.id = i.tenant_id "
            "WHERE t.slug = %s",
            (tenant,),
        ).fetchone()[0]


def test_upload_loads_stores_indexes_and_is_idempotent(tenant, tmp_path: Path):
    api = client(tenant, tmp_path)
    data = make_csv(rows(4))
    first = api.post("/v1/ingest?name=main&prune=true", content=data)
    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["status"], body["inserted"], body["indexing"]) == ("loaded", 4, "started")
    assert body["stored_as"] == f"{tenant}/main.csv"
    assert (tmp_path / tenant / "main.csv").read_bytes() == data
    assert len(list((tmp_path / tenant / "history").iterdir())) == 1

    # The background task has run by now: the rows are searchable.
    hits = api.post(
        "/v1/search",
        json={"query": "robot garden", "mode": "fts", "rerank": False},
        headers={"Content-Type": "application/json"},
    ).json()["hits"]
    assert len(hits) == 4

    second = api.post("/v1/ingest?name=main&prune=true", content=data).json()
    assert (second["inserted"], second["unchanged"], second["indexing"]) == (0, 4, "not needed")
    assert count(tenant) == 4


def test_broken_upload_is_rejected_with_the_report(tenant, tmp_path: Path):
    api = client(tenant, tmp_path)
    api.post("/v1/ingest", content=make_csv(rows(3)))
    broken = rows(3)
    broken[1]["kind"] = "podcast"
    response = api.post("/v1/ingest", content=make_csv(broken))
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["status"] == "rejected"
    assert "line 4, kind:" in detail["report"]
    assert count(tenant) == 3


def test_upload_limits_and_auth(tenant, tmp_path: Path):
    small = client(tenant, tmp_path, max_upload_bytes=200)
    assert small.post("/v1/ingest", content=make_csv(rows(3))).status_code == 413
    api = client(tenant, tmp_path)
    assert api.post("/v1/ingest?name=../evil", content=b"x").status_code == 422
    anonymous = TestClient(create_app()).post("/v1/ingest", content=make_csv(rows(1)))
    assert anonymous.status_code == 401
    assert count(tenant) == 0


def test_sync_reloads_an_uploaded_source(tenant, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ADA_UPLOADS_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        api = client(tenant, tmp_path)
        api.post("/v1/ingest?name=main", content=make_csv(rows(2)))
        (tmp_path / tenant / "main.csv").write_bytes(make_csv(rows(5)))
        assert ingest_cli(["sync", "--tenant", tenant]) == 0
        assert count(tenant) == 5
    finally:
        get_settings.cache_clear()
