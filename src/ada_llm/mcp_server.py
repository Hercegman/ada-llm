"""MCP server: the catalogue as tools that an AI agent can call.

MCP (Model Context Protocol) is a standard way to give a model tools. A client such
as Claude Code connects, lists the tools with their typed inputs, and calls them.
The server decides what the tools may do: here, read one tenant's catalogue.

Design notes:
- Three tools only. Fewer, well-described tools are used more reliably than many.
- Inputs are narrow and typed, outputs are structured and small.
- Failures raise ToolError with a hint for the next step, so the model can recover.
- The tenant comes from the API key, never from a tool argument.
"""

from contextvars import ContextVar
from typing import Annotated

import psycopg
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pgvector.psycopg import register_vector_async
from pydantic import BaseModel, Field
from starlette.applications import Starlette

from ada_llm import audit, auth
from ada_llm.api.deps import request_dsn, tenant_connection
from ada_llm.auth import TenantContext
from ada_llm.config import Settings, get_settings
from ada_llm.retrieval.models import Embedder, Reranker
from ada_llm.retrieval.runtime import default_embedder, default_reranker, search_config
from ada_llm.retrieval.search import search

INSTRUCTIONS = (
    "Tools for one streaming catalogue (films and series). Start with search_catalogue. "
    "Use the source_id values it returns for get_title and recommend. Only state facts "
    "that a tool returned, and cite titles by name."
)
SNIPPET_CHARS = 400
DESCRIPTION_CHARS = 2500

# Tests and the in-process agent set the tenant here. Over HTTP it comes from the key.
tenant_override: ContextVar[TenantContext | None] = ContextVar("tenant_override", default=None)


class Dependencies:
    """What the tools need. Replaced in tests with stand-in models."""

    def __init__(self) -> None:
        self.settings: Settings = get_settings()
        self.embedder: Embedder | None = None
        self.reranker: Reranker | None = None
        self.strategy: str | None = None

    def get_embedder(self) -> Embedder:
        return self.embedder or default_embedder()

    def get_reranker(self) -> Reranker:
        return self.reranker or default_reranker()


deps = Dependencies()


class ApiKeyVerifier:
    """Checks the bearer token against the API keys table."""

    async def verify_token(self, token: str) -> AccessToken | None:
        async with await psycopg.AsyncConnection.connect(request_dsn(deps.settings)) as conn:
            context = await auth.resolve_key(conn, token)
        if context is None:
            return None
        return AccessToken(
            token=token,
            client_id=str(context.key_id),
            scopes=[],
            claims={"tenant_id": context.tenant_id, "tenant": context.slug},
        )


def current_tenant() -> TenantContext:
    override = tenant_override.get()
    if override is not None:
        return override
    token = get_access_token()
    if token is None or not token.claims:
        raise ToolError("Not authenticated. Send an API key as a Bearer token.")
    return TenantContext(token.claims["tenant_id"], token.claims["tenant"], int(token.client_id))


class TitleHit(BaseModel):
    source_id: str = Field(description="Id to pass to get_title or recommend.")
    title: str
    snippet: str = Field(description="The part of the description that matched.")
    source_url: str
    score: float = Field(description="Relevance. Higher is better. Compare within one call only.")


class SearchResult(BaseModel):
    query: str
    results: list[TitleHit]


class TitleDetails(BaseModel):
    source_id: str
    title: str
    kind: str = Field(description="movie or series")
    genres: list[str]
    description: str
    language: str | None
    release_year: int | None
    runtime_min: int | None
    provider: str | None
    package: str = Field(description="Subscription package that includes the title.")
    available_from: str
    available_to: str | None = Field(description="Empty when the title has no end date.")
    source_url: str


class Recommendations(BaseModel):
    based_on: str
    results: list[TitleHit]


def build_server(settings: Settings | None = None) -> MCPServer:
    settings = settings or deps.settings
    secured = settings.auth_required
    server = MCPServer(
        "ada-catalogue",
        instructions=INSTRUCTIONS,
        token_verifier=ApiKeyVerifier() if secured else None,
        auth=AuthSettings(
            issuer_url=settings.public_url,
            resource_server_url=settings.public_url.rstrip("/") + "/mcp",
            # Keys are opaque and exist only in this server's own table, so there is
            # no audience to compare. The verifier looks every token up there.
            validate_token_resource=False,
        )
        if secured
        else None,
    )

    @server.tool()
    async def search_catalogue(
        query: Annotated[
            str,
            Field(
                min_length=2,
                max_length=300,
                description="What to look for, in plain words: a plot, a theme, a name.",
            ),
        ],
        limit: Annotated[int, Field(ge=1, le=10, description="How many titles to return.")] = 5,
    ) -> SearchResult:
        """Find titles in the catalogue by meaning and by exact words.

        Use this first. It returns the best matching titles with a snippet. An empty
        result list means the catalogue has nothing on the topic: say so, do not guess.
        """
        context = current_tenant()
        async with await tenant_connection(deps.settings, context.tenant_id) as conn:
            audit_id = await audit.start(conn, context, "mcp:search_catalogue", query)
            hits = await search(
                conn,
                context.tenant_id,
                query,
                embedder=deps.get_embedder(),
                config=search_config(deps.settings, deps.strategy),
                reranker=deps.get_reranker(),
                top_k=limit,
            )
            await audit.finish(conn, audit_id, outcome=f"{len(hits)} hits")
        return SearchResult(
            query=query,
            results=[
                TitleHit(
                    source_id=hit.source_id,
                    title=hit.title,
                    snippet=hit.text[:SNIPPET_CHARS],
                    source_url=hit.source_url,
                    score=round(hit.score, 4),
                )
                for hit in hits
            ],
        )

    @server.tool()
    async def get_title(
        source_id: Annotated[
            str,
            Field(min_length=1, max_length=64, description="A source_id from search_catalogue."),
        ],
    ) -> TitleDetails:
        """Get every catalogue field of one title: genres, year, runtime, package, availability.

        Use it after search_catalogue when the question needs details the snippet lacks.
        """
        context = current_tenant()
        async with await tenant_connection(deps.settings, context.tenant_id) as conn:
            audit_id = await audit.start(conn, context, "mcp:get_title", source_id)
            cur = await conn.execute(
                "SELECT source_id, title, kind, genres, description, language, release_year, "
                "runtime_min, provider, package, available_from::text, available_to::text, "
                "source_url FROM catalogue_items WHERE tenant_id = %s AND source_id = %s",
                (context.tenant_id, source_id),
            )
            found = await cur.fetchone()
            await audit.finish(conn, audit_id, outcome="found" if found else "not_found")
        if found is None:
            raise ToolError(
                f"No title with source_id {source_id!r} in this catalogue. Ids are not guessable: "
                "call search_catalogue and use a source_id from its results."
            )
        fields = dict(zip(TitleDetails.model_fields, found, strict=True))
        fields["description"] = fields["description"][:DESCRIPTION_CHARS]
        return TitleDetails(**fields)

    @server.tool()
    async def recommend(
        source_id: Annotated[
            str,
            Field(
                min_length=1,
                max_length=64,
                description="The source_id of a title the user likes.",
            ),
        ],
        limit: Annotated[int, Field(ge=1, le=10, description="How many titles to return.")] = 5,
    ) -> Recommendations:
        """Recommend titles from this catalogue that are similar to a given title.

        Similarity is measured on the descriptions. To recommend from a free-text wish
        such as "something like a heist comedy", use search_catalogue instead.
        """
        context = current_tenant()
        scope = search_config(deps.settings, deps.strategy)
        async with await tenant_connection(deps.settings, context.tenant_id) as conn:
            await register_vector_async(conn)
            audit_id = await audit.start(conn, context, "mcp:recommend", source_id)
            params = {
                "tenant_id": context.tenant_id,
                "source_id": source_id,
                "strategy": scope.strategy,
                "model": deps.get_embedder().model,
            }
            cur = await conn.execute(
                "SELECT i.id, i.title, c.embedding FROM catalogue_items i "
                "JOIN catalogue_chunks c ON c.item_id = i.id AND c.chunk_index = 0 "
                "AND c.strategy = %(strategy)s AND c.embedding_model = %(model)s "
                "WHERE i.tenant_id = %(tenant_id)s AND i.source_id = %(source_id)s",
                params,
            )
            seed = await cur.fetchone()
            if seed is None:
                await audit.finish(conn, audit_id, outcome="not_found")
                raise ToolError(
                    f"No title with source_id {source_id!r} in this catalogue. "
                    "Call search_catalogue first and use a source_id from its results."
                )
            await conn.execute("SET hnsw.iterative_scan = strict_order")
            cur = await conn.execute(
                "SELECT i.source_id, i.title, c.body, i.source_url, "
                "1 - (c.embedding <=> %(vector)s) AS score "
                "FROM catalogue_chunks c JOIN catalogue_items i ON i.id = c.item_id "
                "WHERE c.tenant_id = %(tenant_id)s AND c.strategy = %(strategy)s "
                "AND c.embedding_model = %(model)s AND c.item_id <> %(seed)s "
                "ORDER BY c.embedding <=> %(vector)s LIMIT %(limit)s",
                {**params, "vector": seed[2], "seed": seed[0], "limit": limit * 4},
            )
            results: list[TitleHit] = []
            seen: set[str] = set()
            for found_id, title, body, url, score in await cur.fetchall():
                if found_id not in seen and len(results) < limit:
                    seen.add(found_id)
                    results.append(
                        TitleHit(
                            source_id=found_id,
                            title=title,
                            snippet=body[:SNIPPET_CHARS],
                            source_url=url,
                            score=round(float(score), 4),
                        )
                    )
            await audit.finish(conn, audit_id, outcome=f"{len(results)} hits")
        return Recommendations(based_on=seed[1], results=results)

    return server


def http_app(server: MCPServer, settings: Settings) -> Starlette:
    """The Streamable HTTP app, served at /mcp.

    Stateless and JSON: each call is one plain request and response, which is all
    these tools need and works behind any load balancer. DNS rebinding protection
    stays on: only the listed Host values are accepted.
    """
    hosts = [host.strip() for host in settings.mcp_allowed_hosts.split(",") if host.strip()]
    origins = [origin.strip() for origin in settings.mcp_allowed_origins.split(",") if origin]
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=origins,
        ),
    )
