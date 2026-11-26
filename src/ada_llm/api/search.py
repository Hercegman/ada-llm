"""Search endpoint: hybrid retrieval over one tenant's catalogue."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ada_llm import audit
from ada_llm.api.deps import AuthorizationHeader, SettingsDep, authenticate, tenant_connection
from ada_llm.retrieval.models import Embedder, Reranker
from ada_llm.retrieval.runtime import default_embedder, default_reranker, search_config
from ada_llm.retrieval.search import SearchConfig, search

router = APIRouter(prefix="/v1", tags=["search"])


def embedder() -> Embedder:
    return default_embedder()


def reranker() -> Reranker:
    return default_reranker()


def config(settings: SettingsDep) -> SearchConfig:
    return search_config(settings)


class SearchRequest(BaseModel):
    # Only for development with ADA_AUTH_REQUIRED=false. Normally the API key decides.
    tenant: str | None = Field(default=None, max_length=63)
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=20)
    mode: Literal["vector", "fts", "hybrid"] = "hybrid"
    rerank: bool = True


class SearchHit(BaseModel):
    source_id: str
    title: str
    source_url: str
    chunk_index: int
    text: str
    score: float
    ranks: dict[str, int]


class SearchResponse(BaseModel):
    tenant: str
    query: str
    hits: list[SearchHit]


@router.post("/search")
async def search_catalogue(
    request: SearchRequest,
    settings: SettingsDep,
    embedding_model: Annotated[Embedder, Depends(embedder)],
    rerank_model: Annotated[Reranker, Depends(reranker)],
    search_settings: Annotated[SearchConfig, Depends(config)],
    authorization: AuthorizationHeader = None,
) -> SearchResponse:
    context = await authenticate(settings, authorization, request.tenant)
    async with await tenant_connection(settings, context.tenant_id) as conn:
        audit_id = await audit.start(conn, context, "search", request.query)
        hits = await search(
            conn,
            context.tenant_id,
            request.query,
            embedder=embedding_model,
            config=search_settings,
            mode=request.mode,
            reranker=rerank_model if request.rerank else None,
            top_k=request.top_k,
        )
        await audit.finish(conn, audit_id, outcome=f"{len(hits)} hits")
    return SearchResponse(
        tenant=context.slug,
        query=request.query,
        hits=[
            SearchHit(
                source_id=hit.source_id,
                title=hit.title,
                source_url=hit.source_url,
                chunk_index=hit.chunk_index,
                text=hit.text,
                score=hit.score,
                ranks=hit.ranks,
            )
            for hit in hits
        ],
    )
