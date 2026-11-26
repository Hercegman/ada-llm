"""Token budgets: per request (what fits in the prompt) and per tenant per day.

A token is the unit a model reads and bills by, roughly four characters of English.
Budgets keep one request from flooding the context and one tenant from running up
the bill. Counts before the call are estimates. After the call the model's own
usage numbers are recorded.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

import psycopg

from ada_llm.retrieval.search import Hit

CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def fit_sources(hits: list[Hit], max_tokens: int) -> list[Hit]:
    """Keep the best-ranked sources that fit. The first one is cut to size if it must be."""
    kept: list[Hit] = []
    used = 0
    for hit in hits:
        cost = estimate_tokens(hit.text) + 4
        if used + cost > max_tokens:
            if not kept:
                hit.text = hit.text[: max(max_tokens - 4, 1) * CHARS_PER_TOKEN]
                kept.append(hit)
            break
        kept.append(hit)
        used += cost
    return kept


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    estimated: bool = True

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


async def tokens_used_today(conn: psycopg.AsyncConnection, tenant_id: int) -> int:
    cur = await conn.execute(
        "SELECT coalesce(sum(input_tokens + output_tokens), 0) FROM token_usage "
        "WHERE tenant_id = %s AND day = %s",
        (tenant_id, datetime.now(UTC).date()),
    )
    return int((await cur.fetchone())[0])  # type: ignore[index]


async def record_usage(
    conn: psycopg.AsyncConnection, tenant_id: int, model: str, usage: Usage
) -> None:
    await conn.execute(
        "INSERT INTO token_usage (tenant_id, day, model, requests, input_tokens, output_tokens) "
        "VALUES (%s, %s, %s, 1, %s, %s) "
        "ON CONFLICT (tenant_id, day, model) DO UPDATE SET "
        "requests = token_usage.requests + 1, "
        "input_tokens = token_usage.input_tokens + EXCLUDED.input_tokens, "
        "output_tokens = token_usage.output_tokens + EXCLUDED.output_tokens",
        (tenant_id, datetime.now(UTC).date(), model, usage.input_tokens, usage.output_tokens),
    )
