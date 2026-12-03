"""The MCP server: tools through the in-memory client, security over real HTTP."""

import asyncio
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from mcp import Client

from ada_llm import mcp_server
from ada_llm.auth import TenantContext
from ada_llm.config import get_settings
from ada_llm.ingest.pipeline import ingest
from ada_llm.ingest.store import Source, find_tenant
from ada_llm.main import create_app
from ada_llm.migrate import migrate
from ada_llm.retrieval.chunking import STRATEGIES, Strategy
from ada_llm.retrieval.index import index_catalogue
from ada_llm.retrieval.models import HashingEmbedder, OverlapReranker
from helpers import ROW, api_key_header, make_csv

pytestmark = pytest.mark.integration

DSN = get_settings().database_url
EMBEDDER = HashingEmbedder(384)
STRATEGY = Strategy("test-mcp", max_chars=300, overlap_chars=40)
TITLES = {
    "10": ("Iron Garden", "A lonely robot tends a greenhouse on Mars and grows roses."),
    "11": ("Rose Protocol", "A gardening robot on Mars protects its roses from a dust storm."),
    "12": ("Tax Season", "An accountant uncovers fraud inside a small town bakery."),
}


@pytest.fixture(scope="module", autouse=True)
def _wiring() -> Iterator[None]:
    migrate(DSN)
    STRATEGIES[STRATEGY.name] = STRATEGY
    mcp_server.deps.embedder = EMBEDDER
    mcp_server.deps.reranker = OverlapReranker()
    mcp_server.deps.strategy = STRATEGY.name
    yield
    del STRATEGIES[STRATEGY.name]
    mcp_server.deps.embedder = mcp_server.deps.reranker = mcp_server.deps.strategy = None


@pytest.fixture
def tenant() -> Iterator[TenantContext]:
    slug = f"test-{uuid.uuid4().hex[:12]}"
    data = make_csv(
        [{**ROW, "source_id": key, "title": t, "description": d} for key, (t, d) in TITLES.items()]
    )

    async def setup() -> int:
        async with await psycopg.AsyncConnection.connect(DSN) as conn:
            await ingest(conn, Source(slug, "csv", "memory.csv", True), data)
            tenant_id = await find_tenant(conn, slug)
            await conn.commit()
            await index_catalogue(conn, EMBEDDER, STRATEGY, tenant_id=tenant_id)
            return tenant_id

    yield TenantContext(asyncio.run(setup()), slug)
    with psycopg.connect(DSN) as conn:
        conn.execute("DELETE FROM tenants WHERE slug = %s", (slug,))


def call(context: TenantContext, tool: str, arguments: dict):
    async def run():
        token = mcp_server.tenant_override.set(context)
        try:
            async with Client(mcp_server.build_server()) as client:
                return await client.call_tool(tool, arguments)
        finally:
            mcp_server.tenant_override.reset(token)

    return asyncio.run(run())


def test_tools_are_listed_with_typed_schemas(tenant):
    async def run():
        async with Client(mcp_server.build_server()) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in asyncio.run(run())}
    assert set(tools) == {
        "search_catalogue",
        "get_title",
        "recommend",
        "find_scene",
        "get_chapters",
    }
    search = tools["search_catalogue"].input_schema
    assert search["required"] == ["query"]
    assert search["properties"]["limit"]["maximum"] == 10
    assert search["properties"]["query"]["description"]
    assert tools["get_title"].output_schema["properties"]["genres"]["type"] == "array"
    assert "Use this first" in tools["search_catalogue"].description


def test_search_catalogue(tenant):
    result = call(tenant, "search_catalogue", {"query": "robot roses greenhouse", "limit": 2})
    assert not result.is_error
    found = result.structured_content["results"]
    assert len(found) == 2
    assert {hit["source_id"] for hit in found} == {"10", "11"}
    assert found[0]["source_url"].startswith("https://")
    assert "Tax Season" not in str(found)


def test_get_title_and_recoverable_error(tenant):
    details = call(tenant, "get_title", {"source_id": "12"}).structured_content
    assert details["title"] == "Tax Season"
    assert details["genres"] == ["Drama", "Fantasy"]
    assert details["package"] == "premium"
    assert details["available_to"] is None

    missing = call(tenant, "get_title", {"source_id": "999"})
    assert missing.is_error
    message = missing.content[0].text
    assert "No title with source_id '999'" in message
    assert "call search_catalogue" in message


def test_recommend_excludes_the_seed_title(tenant):
    result = call(tenant, "recommend", {"source_id": "10", "limit": 2}).structured_content
    assert result["based_on"] == "Iron Garden"
    ids = [hit["source_id"] for hit in result["results"]]
    assert ids[0] == "11"
    assert "10" not in ids
    assert call(tenant, "recommend", {"source_id": "nope"}).is_error


def test_invalid_arguments_are_rejected_before_the_tool_runs(tenant):
    too_many = call(tenant, "search_catalogue", {"query": "robot", "limit": 500})
    assert too_many.is_error
    assert call(tenant, "search_catalogue", {}).is_error


def test_tool_calls_are_audited(tenant):
    call(tenant, "search_catalogue", {"query": "robot roses"})
    call(tenant, "get_title", {"source_id": "999"})
    with psycopg.connect(DSN) as conn:
        rows = conn.execute(
            "SELECT action, outcome FROM audit_log WHERE tenant_id = %s ORDER BY id",
            (tenant.tenant_id,),
        ).fetchall()
    assert rows == [("mcp:search_catalogue", "3 hits"), ("mcp:get_title", "not_found")]


INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Host": "localhost:8000"}


def test_http_endpoint_requires_a_key_and_a_known_host(tenant):
    with TestClient(create_app()) as client:
        anonymous = client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert anonymous.status_code == 401

        key = api_key_header(tenant.slug)
        rebinding = client.post(
            "/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **key, "Host": "evil.example"}
        )
        assert rebinding.status_code == 421

        wrong = {"Authorization": "Bearer ada_not-a-real-key"}
        assert (
            client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **wrong}).status_code
            == 401
        )

        accepted = client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **key})
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["result"]["serverInfo"]["name"] == "ada-catalogue"

        listing = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "get_title", "arguments": {"source_id": "12"}},
        }
        called = client.post("/mcp", json=listing, headers={**MCP_HEADERS, **key})
        assert called.status_code == 200, called.text
        assert called.json()["result"]["structuredContent"]["title"] == "Tax Season"
