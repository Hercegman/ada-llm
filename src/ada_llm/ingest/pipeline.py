"""The ingestion pipeline: fetch -> validate -> PII scrub -> idempotent upsert -> log."""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from ada_llm.config import Settings
from ada_llm.http import http_get
from ada_llm.ingest import store
from ada_llm.ingest.pii import scrub_row
from ada_llm.ingest.reader import format_report, read_catalogue
from ada_llm.ingest.store import PruneRefused, Source, UpsertStats

_SHEET_ID = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]+)")
_SHEET_GID = re.compile(r"[#&?]gid=(\d+)")
_BARE_ID = re.compile(r"[A-Za-z0-9_-]{20,}")


@dataclass
class Outcome:
    status: str  # "loaded", "rejected" or "dry-run"
    report: str
    stats: UpsertStats = field(default_factory=UpsertStats)
    pii: Counter[str] = field(default_factory=Counter)

    @property
    def ok(self) -> bool:
        return self.status != "rejected"


def sheet_export_url(location: str, template: str) -> str:
    """Turn a Google Sheets link or a bare sheet id into its CSV export URL."""
    match = _SHEET_ID.search(location)
    if match:
        sheet_id = match.group(1)
    elif _BARE_ID.fullmatch(location):
        sheet_id = location
    else:
        raise ValueError(f"Not a Google Sheets link or id: {location}")
    gid = _SHEET_GID.search(location)
    return template.format(sheet_id=sheet_id, gid=gid.group(1) if gid else "0")


def fetch_source(
    source: Source, settings: Settings, *, get: Callable[..., bytes | None] = http_get
) -> bytes:
    """Read the raw bytes of a source. Raises OSError or ValueError when it cannot."""
    if source.kind == "csv":
        return Path(source.location).read_bytes()
    if source.kind == "upload":
        # Uploaded files live in object storage. This path is used by `sync`.
        import asyncio

        from ada_llm.storage import make_store

        return asyncio.run(make_store(settings).get(source.location))
    url = sheet_export_url(source.location, settings.sheets_export_url)
    body = get(url, user_agent=settings.dataset_user_agent)
    if body is None:
        raise ValueError(f"Sheet not found: {source.location}")
    return body


async def ingest(
    conn: psycopg.AsyncConnection,
    source: Source,
    data: bytes,
    *,
    tenant_name: str | None = None,
    dry_run: bool = False,
    max_delete_ratio: float = 1.0,
) -> Outcome:
    """Run one source through the pipeline in a single transaction.

    Either the whole file is applied or nothing is. A rejected file leaves the
    catalogue untouched and only adds a line to the run log.
    """
    started_at = datetime.now(UTC)
    result = read_catalogue(data)
    report = format_report(result, source=source.location)
    if dry_run:
        return Outcome("dry-run" if result.ok else "rejected", report)

    async with conn.transaction():
        tenant_id = await store.ensure_tenant(conn, source.tenant, tenant_name)
        if not result.ok:
            await store.record_run(
                conn,
                tenant_id,
                source,
                status="rejected",
                started_at=started_at,
                rows_total=result.total,
                problems=len(result.errors),
                detail=report,
            )
            return Outcome("rejected", report)

        pii: Counter[str] = Counter()
        rows = []
        for row in result.rows:
            clean, found = scrub_row(row)
            rows.append(clean)
            pii += found
        source_ref = await store.register_source(conn, tenant_id, source)
        try:
            stats = await store.upsert_rows(
                conn,
                tenant_id,
                source_ref,
                rows,
                prune=source.prune,
                max_delete_ratio=max_delete_ratio,
            )
        except PruneRefused as exc:  # raised before any catalogue write
            refusal = f"{source.location}: REJECTED. {exc}"
            await store.record_run(
                conn,
                tenant_id,
                source,
                status="rejected",
                started_at=started_at,
                rows_total=result.total,
                detail=refusal,
            )
            return Outcome("rejected", refusal)
        await store.record_run(
            conn,
            tenant_id,
            source,
            status="loaded",
            started_at=started_at,
            rows_total=result.total,
            stats=stats,
            pii_scrubbed=sum(pii.values()),
        )
    summary = (
        f"{report}\n  tenant {source.tenant}: {stats.inserted} inserted, {stats.updated} updated, "
        f"{stats.unchanged} unchanged, {stats.deleted} deleted. Writes: {stats.writes}."
    )
    if pii:
        found = ", ".join(f"{count} {label}" for label, count in sorted(pii.items()))
        summary += f"\n  PII scrubbed: {found}."
    return Outcome("loaded", summary, stats, pii)
