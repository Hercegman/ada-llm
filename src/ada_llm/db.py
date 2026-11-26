"""Database access. Phase 0 only probes that Postgres and pgvector are usable."""

import psycopg
from pydantic import BaseModel


class DatabaseStatus(BaseModel):
    reachable: bool
    pgvector: str | None = None
    error: str | None = None


async def probe_database(database_url: str, connect_timeout_s: int = 2) -> DatabaseStatus:
    """Connect once and report the installed pgvector version, if any."""
    try:
        conn = await psycopg.AsyncConnection.connect(
            database_url, connect_timeout=connect_timeout_s
        )
        async with conn:
            cur = await conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            row = await cur.fetchone()
    except psycopg.Error as exc:
        return DatabaseStatus(reachable=False, error=type(exc).__name__)
    return DatabaseStatus(reachable=True, pgvector=row[0] if row else None)
