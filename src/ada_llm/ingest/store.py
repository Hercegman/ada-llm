"""Catalogue storage: tenants, idempotent upserts, sources and the run log.

Idempotent means running the same load twice leaves the database exactly as one run
did. Each row carries a hash of its content. A reload compares hashes first and
writes only rows that are new or different, so an unchanged file writes nothing.
"""

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.rows import dict_row

from ada_llm.ingest.pii import scrub_row
from ada_llm.ingest.schema import CSV_COLUMNS, CatalogueRow

LOCK_NAMESPACE = 1  # advisory lock class for "catalogue of one tenant"

_COLUMNS = ", ".join(CSV_COLUMNS)
_VALUES = ", ".join(f"%({name})s" for name in CSV_COLUMNS)
_UPDATES = ", ".join(f"{name} = EXCLUDED.{name}" for name in CSV_COLUMNS if name != "source_id")
# Column names come from the schema model, never from input.
UPSERT_SQL = (
    f"INSERT INTO catalogue_items (tenant_id, source_ref, {_COLUMNS}, content_hash) "  # noqa: S608
    f"VALUES (%(tenant_id)s, %(source_ref)s, {_VALUES}, %(content_hash)s) "
    f"ON CONFLICT (tenant_id, source_id) DO UPDATE SET {_UPDATES}, "
    "source_ref = EXCLUDED.source_ref, content_hash = EXCLUDED.content_hash, updated_at = now()"
)
SELECT_ITEMS_SQL = (
    f"SELECT source_ref, content_hash, {_COLUMNS} FROM catalogue_items WHERE tenant_id = %s"  # noqa: S608
)


class PruneRefused(Exception):
    """A prune would delete a suspiciously large share of a source's rows."""

    def __init__(self, stale: int, owned: int, limit: float) -> None:
        super().__init__(
            f"prune refused: the source would delete {stale} of its {owned} stored rows, "
            f"more than the allowed {limit:.0%}. If that is intended, raise --max-delete-ratio."
        )


@dataclass
class UpsertStats:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0

    @property
    def writes(self) -> int:
        return self.inserted + self.updated + self.deleted


@dataclass(frozen=True)
class Source:
    tenant: str
    kind: str  # "csv" or "sheets"
    location: str
    prune: bool = False


def content_hash(row: CatalogueRow) -> str:
    canonical = json.dumps(row.to_csv_row(), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _params(tenant_id: int, source_ref: int, row: CatalogueRow) -> dict[str, object]:
    return {
        **row.model_dump(),
        "tenant_id": tenant_id,
        "source_ref": source_ref,
        "content_hash": content_hash(row),
    }


async def find_tenant(conn: psycopg.AsyncConnection, slug: str) -> int | None:
    cur = await conn.execute("SELECT id FROM tenants WHERE slug = %s", (slug,))
    found = await cur.fetchone()
    return found[0] if found else None


async def ensure_tenant(conn: psycopg.AsyncConnection, slug: str, name: str | None = None) -> int:
    tenant_id = await find_tenant(conn, slug)
    if tenant_id is not None:
        return tenant_id
    cur = await conn.execute(
        "INSERT INTO tenants (slug, name) VALUES (%s, %s) "
        "ON CONFLICT (slug) DO UPDATE SET slug = EXCLUDED.slug RETURNING id",
        (slug, name or slug),
    )
    return (await cur.fetchone())[0]  # type: ignore[index]


async def upsert_rows(
    conn: psycopg.AsyncConnection,
    tenant_id: int,
    source_ref: int,
    rows: list[CatalogueRow],
    *,
    prune: bool,
    max_delete_ratio: float = 1.0,
) -> UpsertStats:
    """Write new and changed rows. With prune, delete this source's rows the file lost.

    Raises PruneRefused before any write when the prune would delete more than
    `max_delete_ratio` of the source's rows: a truncated file must not empty a catalogue.
    """
    # One load per tenant at a time, so the hash comparison below cannot go stale.
    await conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_NAMESPACE, tenant_id))
    cur = await conn.execute(
        "SELECT source_id, content_hash, source_ref FROM catalogue_items WHERE tenant_id = %s",
        (tenant_id,),
    )
    existing = {source_id: (digest, ref) for source_id, digest, ref in await cur.fetchall()}

    stale: list[str] = []
    if prune:
        incoming = {row.source_id for row in rows}
        owned = [source_id for source_id, (_, ref) in existing.items() if ref == source_ref]
        stale = sorted(source_id for source_id in owned if source_id not in incoming)
        if stale and len(stale) / len(owned) > max_delete_ratio:
            raise PruneRefused(len(stale), len(owned), max_delete_ratio)

    stats = UpsertStats()
    changed: list[dict[str, object]] = []
    for row in rows:
        params = _params(tenant_id, source_ref, row)
        known = existing.get(row.source_id)
        if known == (params["content_hash"], source_ref):
            stats.unchanged += 1
            continue
        changed.append(params)
        if known is None:
            stats.inserted += 1
        else:
            stats.updated += 1
    if changed:
        async with conn.cursor() as write:
            await write.executemany(UPSERT_SQL, changed)
    if stale:
        cur = await conn.execute(
            "DELETE FROM catalogue_items WHERE tenant_id = %s AND source_id = ANY(%s)",
            (tenant_id, stale),
        )
        stats.deleted = cur.rowcount
    return stats


async def rescrub(conn: psycopg.AsyncConnection, tenant_id: int) -> tuple[int, int, Counter[str]]:
    """Backfill: run the current PII rules over rows that are already stored.

    Needed when a rule is added after data was loaded. Returns rows checked, rows
    rewritten and what was found. Rows that are already clean are not written.
    """
    await conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_NAMESPACE, tenant_id))
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(SELECT_ITEMS_SQL, (tenant_id,))
        stored = await cur.fetchall()
    found: Counter[str] = Counter()
    changed: list[dict[str, object]] = []
    for record in stored:
        source_ref = record.pop("source_ref")
        old_hash = record.pop("content_hash")
        row, counts = scrub_row(CatalogueRow(**record))
        found += counts
        params = _params(tenant_id, source_ref, row)
        if params["content_hash"] != old_hash:
            changed.append(params)
    if changed:
        async with conn.cursor() as write:
            await write.executemany(UPSERT_SQL, changed)
    return len(stored), len(changed), found


async def register_source(conn: psycopg.AsyncConnection, tenant_id: int, source: Source) -> int:
    """Remember where a tenant's catalogue comes from, so `sync` can reload it."""
    cur = await conn.execute(
        "SELECT id, prune FROM catalogue_sources "
        "WHERE tenant_id = %s AND kind = %s AND location = %s",
        (tenant_id, source.kind, source.location),
    )
    known = await cur.fetchone()
    if known is not None and known[1] == source.prune:
        return known[0]
    cur = await conn.execute(
        "INSERT INTO catalogue_sources (tenant_id, kind, location, prune) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (tenant_id, kind, location) DO UPDATE SET prune = EXCLUDED.prune "
        "RETURNING id",
        (tenant_id, source.kind, source.location, source.prune),
    )
    return (await cur.fetchone())[0]  # type: ignore[index]


async def forget_source(conn: psycopg.AsyncConnection, source: Source) -> int | None:
    """Unregister a source and delete the rows it supplied. Returns rows deleted."""
    cur = await conn.execute(
        "SELECT s.id, (SELECT count(*) FROM catalogue_items i WHERE i.source_ref = s.id) "
        "FROM catalogue_sources s JOIN tenants t ON t.id = s.tenant_id "
        "WHERE t.slug = %s AND s.kind = %s AND s.location = %s",
        (source.tenant, source.kind, source.location),
    )
    found = await cur.fetchone()
    if found is None:
        return None
    await conn.execute("DELETE FROM catalogue_sources WHERE id = %s", (found[0],))
    return found[1]


async def list_sources(conn: psycopg.AsyncConnection, tenant: str | None = None) -> list[Source]:
    cur = await conn.execute(
        "SELECT t.slug, s.kind, s.location, s.prune FROM catalogue_sources s "
        "JOIN tenants t ON t.id = s.tenant_id "
        "WHERE %(tenant)s::text IS NULL OR t.slug = %(tenant)s ORDER BY t.slug, s.id",
        {"tenant": tenant},
    )
    return [Source(*found) for found in await cur.fetchall()]


async def record_run(
    conn: psycopg.AsyncConnection,
    tenant_id: int,
    source: Source,
    *,
    status: str,
    started_at: datetime,
    rows_total: int = 0,
    stats: UpsertStats | None = None,
    problems: int = 0,
    pii_scrubbed: int = 0,
    detail: str | None = None,
) -> None:
    """Append to the run log: who loaded what, when, and with which result."""
    stats = stats or UpsertStats()
    await conn.execute(
        "INSERT INTO ingest_runs (tenant_id, kind, location, status, rows_total, inserted, "
        "updated, unchanged, deleted, problems, pii_scrubbed, detail, started_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            tenant_id,
            source.kind,
            source.location,
            status,
            rows_total,
            stats.inserted,
            stats.updated,
            stats.unchanged,
            stats.deleted,
            problems,
            pii_scrubbed,
            detail,
            started_at,
        ),
    )
