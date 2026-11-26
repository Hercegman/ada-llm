"""Chat endpoint: a cited answer streamed over Server-Sent Events (SSE).

SSE is a plain HTTP response that stays open while the server writes events, one
after another. The client sees the answer appear word by word instead of waiting
for the whole text.
"""

import asyncio
from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Annotated

import psycopg
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ada_llm import audit
from ada_llm.api.deps import AuthorizationHeader, SettingsDep, authenticate, tenant_connection
from ada_llm.api.search import config as search_config_dep
from ada_llm.api.search import embedder, reranker
from ada_llm.chat import budget
from ada_llm.chat.cache import Cache, NoCache, RedisCache
from ada_llm.chat.llm import ChatModel, GatewayModel
from ada_llm.chat.service import ChatConfig, answer
from ada_llm.retrieval.models import Embedder, Reranker
from ada_llm.retrieval.search import SearchConfig

router = APIRouter(prefix="/v1", tags=["chat"])


@lru_cache
def _gateway(url: str, key: str, timeout_s: float) -> GatewayModel:
    return GatewayModel(url, key, timeout_s=timeout_s)


@lru_cache
def _redis(url: str, ttl_s: int) -> RedisCache:
    return RedisCache(url, ttl_s)


def chat_model(settings: SettingsDep) -> ChatModel:
    return _gateway(settings.gateway_url, settings.gateway_api_key, settings.chat_timeout_s)


def response_cache(settings: SettingsDep) -> Cache:
    return _redis(settings.redis_url, settings.cache_ttl_s) if settings.redis_url else NoCache()


async def _close_audit(connect, audit_id: int, outcome: str, model: str, usage: dict) -> None:
    try:
        async with await connect() as conn:
            await audit.finish(
                conn,
                audit_id,
                outcome=outcome,
                model=model,
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
            )
    except psycopg.Error:
        pass  # the row stays "started", which is itself a signal


class ChatRequest(BaseModel):
    # Only for development with ADA_AUTH_REQUIRED=false. Normally the API key decides.
    tenant: str | None = Field(default=None, max_length=63)
    question: str = Field(min_length=1, max_length=1000)
    model: str | None = Field(default=None, max_length=64)


@router.post(
    "/chat",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def chat(
    request: ChatRequest,
    settings: SettingsDep,
    embedding_model: Annotated[Embedder, Depends(embedder)],
    rerank_model: Annotated[Reranker, Depends(reranker)],
    llm: Annotated[ChatModel, Depends(chat_model)],
    cache: Annotated[Cache, Depends(response_cache)],
    search_settings: Annotated[SearchConfig, Depends(search_config_dep)],
    authorization: AuthorizationHeader = None,
) -> StreamingResponse:
    """Events: `sources`, then `token` (many), then `done`. `error` replaces `done` on failure."""
    allowed = [name.strip() for name in settings.chat_models_allowed.split(",") if name.strip()]
    model = request.model or settings.chat_model
    if model not in allowed:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown model. Allowed: {', '.join(allowed)}"
        )

    context = await authenticate(settings, authorization, request.tenant)

    async def connect() -> psycopg.AsyncConnection:
        return await tenant_connection(settings, context.tenant_id)

    # Checks that need a proper HTTP status run before the stream starts.
    async with await connect() as conn:
        used = await budget.tokens_used_today(conn, context.tenant_id)
        if used >= settings.tenant_daily_token_budget:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"Daily token budget of {settings.tenant_daily_token_budget} is used up.",
            )
        audit_id = await audit.start(conn, context, "chat", request.question)

    chat_config = ChatConfig(
        model=model,
        prompt_version=settings.prompt_version,
        top_k=settings.chat_top_k,
        max_context_tokens=settings.max_context_tokens,
        max_output_tokens=settings.max_output_tokens,
        max_sentences=settings.max_answer_sentences,
        min_rerank_score=settings.min_rerank_score,
        prices=settings.model_prices,
    )

    async def stream() -> AsyncIterator[bytes]:
        # Starlette cancels this generator when the client disconnects. That closes
        # `answer`, which closes the model stream, so no tokens are generated for nobody.
        outcome, usage = "cancelled", {}
        try:
            async for event in answer(
                request.question,
                tenant_id=context.tenant_id,
                tenant=context.slug,
                connect=connect,
                embedder=embedding_model,
                reranker=rerank_model,
                llm=llm,
                cache=cache,
                search_config=search_settings,
                config=chat_config,
            ):
                if event.name == "done":
                    usage = event.data["usage"]
                    outcome = event.data["refusal_reason"] or (
                        "cached" if event.data["cached"] else "answered"
                    )
                elif event.name == "error":
                    outcome = "error"
                yield event.encode()
        finally:
            # Shielded: the audit row must be closed even while the request is cancelled.
            await asyncio.shield(_close_audit(connect, audit_id, outcome, model, usage))

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
