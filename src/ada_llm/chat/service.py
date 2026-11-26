"""One chat turn as a stream of events: guard, retrieve, generate, check, record."""

import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import psycopg

from ada_llm.chat import budget
from ada_llm.chat.budget import Usage, estimate_tokens, fit_sources
from ada_llm.chat.cache import Cache, cache_key, catalogue_fingerprint
from ada_llm.chat.guardrails import check_input, check_output
from ada_llm.chat.llm import ChatModel, LLMError
from ada_llm.chat.prompts import CANARY, REFUSAL, load_prompt, user_message
from ada_llm.observability import metrics, tracing
from ada_llm.observability.logs import get_logger
from ada_llm.retrieval.models import Embedder, Reranker
from ada_llm.retrieval.search import Hit, SearchConfig, search

BLOCKED_MESSAGE = "I can only answer questions about this catalogue."
WITHHELD_MESSAGE = "The answer was withheld because it failed a safety check."

Connect = Callable[[], Awaitable[psycopg.AsyncConnection]]
log = get_logger("ada.chat")


@dataclass(frozen=True)
class ChatConfig:
    model: str
    prompt_version: str = "v1"
    top_k: int = 5
    max_context_tokens: int = 1800
    max_output_tokens: int = 300
    max_sentences: int = 4
    min_rerank_score: float | None = None  # below this, the best hit is treated as no hit
    prices: dict[str, list[float]] = field(default_factory=dict)  # USD per million tokens


@dataclass
class Event:
    """One server-sent event. `name` is the SSE event type, `data` is JSON."""

    name: str
    data: dict[str, Any] = field(default_factory=dict)

    def encode(self) -> bytes:
        return f"event: {self.name}\ndata: {json.dumps(self.data)}\n\n".encode()


def _source_view(number: int, hit: Hit) -> dict[str, Any]:
    return {
        "n": number,
        "source_id": hit.source_id,
        "title": hit.title,
        "source_url": hit.source_url,
        "chunk_index": hit.chunk_index,
    }


def _done(
    answer: str,
    *,
    config: ChatConfig,
    citations: list[dict[str, Any]] | None = None,
    refused: bool = False,
    reason: str | None = None,
    grounded: bool | None = None,
    support: float | None = None,
    usage: Usage | None = None,
    cached: bool = False,
    blocked: bool = False,
    problems: list[str] | None = None,
) -> Event:
    """The fixed answer schema. Every turn ends with exactly one of these."""
    usage = usage or Usage(0, 0)
    return Event(
        "done",
        {
            "answer": answer,
            "citations": citations or [],
            "refused": refused,
            "refusal_reason": reason,
            "blocked": blocked,
            "grounded": grounded,
            "support": support,
            "problems": problems or [],
            "model": config.model,
            "prompt_version": config.prompt_version,
            "cached": cached,
            "trace_id": tracing.current_trace_id(),
            "usage": {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "estimated": usage.estimated,
            },
        },
    )


def _outcome(data: dict[str, Any]) -> str:
    if data.get("cached"):
        return "cached"
    if data.get("blocked"):
        return "blocked"
    if data.get("refused"):
        return "refused"
    return "answered"


async def answer(
    question: str,
    *,
    tenant_id: int,
    tenant: str = "",
    connect: Connect,
    embedder: Embedder,
    reranker: Reranker | None,
    llm: ChatModel,
    cache: Cache,
    search_config: SearchConfig,
    config: ChatConfig,
) -> AsyncIterator[Event]:
    """The chat turn with its measurements: metrics, one log line, trace attributes."""
    started = time.perf_counter()
    first_token: float | None = None
    outcome = "error"
    final: dict[str, Any] = {}
    try:
        async for event in _pipeline(
            question,
            tenant_id=tenant_id,
            connect=connect,
            embedder=embedder,
            reranker=reranker,
            llm=llm,
            cache=cache,
            search_config=search_config,
            config=config,
        ):
            if event.name == "token" and first_token is None:
                first_token = time.perf_counter() - started
                metrics.STAGE_SECONDS.labels("first_token").observe(first_token)
            if event.name == "done":
                final = event.data
                outcome = _outcome(final)
            yield event
    except GeneratorExit:
        outcome = "cancelled"  # the client went away
        raise
    finally:
        total = time.perf_counter() - started
        usage = final.get("usage") or {}
        cost = metrics.cost_usd(
            config.prices, config.model, usage.get("input_tokens", 0), usage.get("output_tokens", 0)
        )
        metrics.CHAT_REQUESTS.labels(tenant, config.model, outcome).inc()
        metrics.STAGE_SECONDS.labels("total").observe(total)
        if final.get("refusal_reason"):
            metrics.REFUSALS.labels(final["refusal_reason"]).inc()
        if final and not final.get("cached"):
            metrics.TOKENS.labels(config.model, "input").inc(usage.get("input_tokens", 0))
            metrics.TOKENS.labels(config.model, "output").inc(usage.get("output_tokens", 0))
            metrics.COST.labels(config.model).inc(cost)
            if final.get("grounded") is False:
                metrics.UNGROUNDED.labels(config.model).inc()
        log.info(
            "chat_turn",
            tenant=tenant,
            model=config.model,
            prompt_version=config.prompt_version,
            outcome=outcome,
            refusal_reason=final.get("refusal_reason"),
            grounded=final.get("grounded"),
            citations=len(final.get("citations") or []),
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cost_usd=round(cost, 6),
            first_token_ms=round(first_token * 1000) if first_token is not None else None,
            total_ms=round(total * 1000),
        )


async def _pipeline(
    question: str,
    *,
    tenant_id: int,
    connect: Connect,
    embedder: Embedder,
    reranker: Reranker | None,
    llm: ChatModel,
    cache: Cache,
    search_config: SearchConfig,
    config: ChatConfig,
) -> AsyncIterator[Event]:
    """Yield `sources`, then `token` events, then one `done`. Errors become an `error` event.

    When the consumer stops iterating (client disconnect), the generator is closed,
    the model stream inside it is closed with it, and generation stops.
    """
    verdict = check_input(question)
    if not verdict.allowed:
        # Refuse before any retrieval or model call: no tokens spent on an attack.
        yield _done(
            BLOCKED_MESSAGE,
            config=config,
            refused=True,
            reason="blocked_input",
            problems=verdict.reasons,
        )
        return
    question = verdict.question

    async with await connect() as conn:
        fingerprint = await catalogue_fingerprint(conn, tenant_id)
        await conn.commit()
        key = cache_key(
            tenant_id,
            " ".join(question.lower().split()),
            config.model,
            config.prompt_version,
            search_config.strategy,
            fingerprint,
        )
        stored = await cache.get(key)
        metrics.CACHE.labels("hit" if stored is not None else "miss").inc()
        if stored is not None:
            yield Event("sources", {"sources": stored["sources"]})
            yield Event("token", {"text": stored["done"]["answer"]})
            yield Event("done", {**stored["done"], "cached": True})
            return

        retrieval_started = time.perf_counter()
        with tracing.span("retrieval", **{"ada.strategy": search_config.strategy}) as current:
            hits = await search(
                conn,
                tenant_id,
                question,
                embedder=embedder,
                config=search_config,
                reranker=reranker,
                top_k=config.top_k,
            )
            current.set_attribute("ada.hits", len(hits))
        metrics.STAGE_SECONDS.labels("retrieval").observe(time.perf_counter() - retrieval_started)
        if (
            hits
            and reranker is not None
            and config.min_rerank_score is not None
            and hits[0].score < config.min_rerank_score
        ):
            hits = []
        if not hits:
            # Nothing relevant was found: refuse without calling the model at all.
            yield _done(REFUSAL, config=config, refused=True, reason="no_context", grounded=True)
            return

        hits = fit_sources(hits, config.max_context_tokens)
        sources = [_source_view(number, hit) for number, hit in enumerate(hits, start=1)]
        yield Event("sources", {"sources": sources})

        prompt = load_prompt("answer", config.prompt_version)
        messages = [
            {"role": "system", "content": prompt.system(max_sentences=config.max_sentences)},
            {"role": "user", "content": user_message(question, hits)},
        ]
        usage = Usage(sum(estimate_tokens(message["content"]) for message in messages), 0)
        parts: list[str] = []
        generation_started = time.perf_counter()
        # Not made the "current" span: a generator must not hold span context across yields.
        generation = tracing.start_span(
            f"chat {config.model}",
            **{
                tracing.GEN_AI_OPERATION: "chat",
                tracing.GEN_AI_PROVIDER: "litellm",
                tracing.GEN_AI_REQUEST_MODEL: config.model,
                "ada.prompt_version": config.prompt_version,
            },
        )
        try:
            async for delta in llm.stream(
                messages, model=config.model, max_tokens=config.max_output_tokens
            ):
                if delta.usage is not None:
                    usage = delta.usage
                if delta.text:
                    parts.append(delta.text)
                    yield Event("token", {"text": delta.text})
        except LLMError as exc:
            tracing.fail(generation, exc)
            yield Event("error", {"code": "model_unavailable", "message": str(exc)})
            return
        finally:
            generation.set_attribute(tracing.GEN_AI_INPUT_TOKENS, usage.input_tokens)
            generation.set_attribute(tracing.GEN_AI_OUTPUT_TOKENS, usage.output_tokens)
            generation.end()
            metrics.STAGE_SECONDS.labels("generation").observe(
                time.perf_counter() - generation_started
            )
        text = "".join(parts).strip()
        if usage.estimated:
            usage.output_tokens = estimate_tokens(text)

        checked = check_output(text, [hit.text for hit in hits], refusal=REFUSAL, canary=CANARY)
        if checked.refused:
            text = REFUSAL  # drop anything the model added after the refusal sentence
        done = _done(
            WITHHELD_MESSAGE if checked.blocked else text,
            config=config,
            citations=[sources[number - 1] for number in checked.cited],
            refused=checked.refused,
            reason="model_refused" if checked.refused else None,
            grounded=checked.grounded,
            support=round(checked.support, 3),
            usage=usage,
            blocked=checked.blocked,
            problems=checked.problems,
        )
        async with conn.transaction():
            await budget.record_usage(conn, tenant_id, config.model, usage)
        if checked.grounded and not checked.blocked:
            await cache.set(key, {"sources": sources, "done": done.data})
        yield done
