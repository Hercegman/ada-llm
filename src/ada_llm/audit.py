"""Audit log: who asked what, when, and how it ended. One row per query."""

import psycopg
import structlog

from ada_llm.auth import TenantContext
from ada_llm.ingest.pii import scrub_text
from ada_llm.observability.tracing import current_trace_id

MAX_DETAIL = 1000


async def start(
    conn: psycopg.AsyncConnection, context: TenantContext, action: str, detail: str
) -> int:
    """Record the query before any work, so it is logged even if the request dies."""
    scrubbed, _ = scrub_text(detail[:MAX_DETAIL])
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    cur = await conn.execute(
        "INSERT INTO audit_log (tenant_id, key_id, action, detail, request_id, trace_id) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (context.tenant_id, context.key_id, action, scrubbed, request_id, current_trace_id()),
    )
    audit_id = (await cur.fetchone())[0]  # type: ignore[index]
    await conn.commit()
    return audit_id


async def finish(
    conn: psycopg.AsyncConnection,
    audit_id: int,
    *,
    outcome: str,
    model: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    await conn.execute(
        "UPDATE audit_log SET outcome = %s, model = %s, input_tokens = %s, output_tokens = %s "
        "WHERE id = %s",
        (outcome, model, input_tokens, output_tokens, audit_id),
    )
    await conn.commit()
