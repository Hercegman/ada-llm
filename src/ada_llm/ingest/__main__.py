"""CLI for catalogue ingestion.

load      validate one CSV file or Google Sheet and load it for a tenant
sync      reload every registered source, once or on an interval
backfill  re-apply the current PII rules to rows that are already stored
sources   list registered sources
forget    unregister a source and delete the rows it supplied
"""

import argparse
import asyncio
import re
import sys
import urllib.error
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from ada_llm.config import Settings, get_settings
from ada_llm.ingest import store
from ada_llm.ingest.pipeline import fetch_source, ingest
from ada_llm.ingest.reader import format_report, read_catalogue
from ada_llm.ingest.store import Source

FETCH_ERRORS = (OSError, ValueError, urllib.error.URLError)
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


def _slug(value: str) -> str:
    if not _SLUG.fullmatch(value):
        raise argparse.ArgumentTypeError("use lowercase letters, digits and hyphens, max 63")
    return value


def _ratio(value: str) -> float:
    number = float(value)
    if not 0 <= number <= 1:
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return number


def _add_source_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tenant", required=True, type=_slug, help="tenant slug")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--csv", help="path to a catalogue CSV file")
    where.add_argument("--sheet", help="Google Sheets link or id, shared by link")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ada_llm.ingest",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    load = sub.add_parser("load", help="load one file or sheet")
    _add_source_args(load)
    load.add_argument("--name", help="display name for a new tenant")
    load.add_argument(
        "--prune",
        action="store_true",
        help="the source is complete: delete its rows that it no longer has",
    )
    load.add_argument(
        "--max-delete-ratio",
        type=_ratio,
        help="refuse a prune that deletes a larger share, default: ADA_PRUNE_MAX_DELETE_RATIO",
    )
    load.add_argument("--dry-run", action="store_true", help="validate only, no database")

    sync = sub.add_parser("sync", help="reload registered sources")
    sync.add_argument("--tenant", type=_slug, help="only this tenant")
    sync.add_argument("--interval-s", type=int, help="repeat every N seconds, default: run once")

    backfill = sub.add_parser("backfill", help="re-scrub stored rows")
    backfill.add_argument("--tenant", type=_slug, help="only this tenant")

    sources = sub.add_parser("sources", help="list registered sources")
    sources.add_argument("--tenant", type=_slug, help="only this tenant")

    forget = sub.add_parser("forget", help="unregister a source and delete its rows")
    _add_source_args(forget)
    return parser


def _csv_location(path: str, settings: Settings) -> str:
    """Store paths relative to the working directory, so host and container agree."""
    resolved = Path(path).resolve()
    try:
        location = resolved.relative_to(Path.cwd()).as_posix()
    except ValueError:
        location = resolved.as_posix()
    if not resolved.is_relative_to(Path(settings.catalogue_dir).resolve()):
        print(
            f"Note: {location} is outside {settings.catalogue_dir}. "
            "The sync container will not see it.",
            file=sys.stderr,
        )
    return location


def _source(args: argparse.Namespace, settings: Settings) -> Source:
    if args.csv:
        return Source(args.tenant, "csv", _csv_location(args.csv, settings), args.prune)
    return Source(args.tenant, "sheets", args.sheet, args.prune)


async def _load(settings: Settings, args: argparse.Namespace) -> int:
    source = _source(args, settings)
    try:
        # In a thread: fetching is blocking I/O (file, HTTP or object storage).
        data = await asyncio.to_thread(fetch_source, source, settings)
    except FETCH_ERRORS as exc:
        print(f"Cannot read {source.location}: {exc}", file=sys.stderr)
        return 1
    if args.dry_run:
        result = read_catalogue(data)
        print(format_report(result, source=source.location))
        return 0 if result.ok else 1
    ratio = settings.prune_max_delete_ratio
    if args.max_delete_ratio is not None:
        ratio = args.max_delete_ratio
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        outcome = await ingest(conn, source, data, tenant_name=args.name, max_delete_ratio=ratio)
    print(outcome.report)
    return 0 if outcome.ok else 1


async def _sync_source(conn: psycopg.AsyncConnection, source: Source, settings: Settings) -> bool:
    """Reload one source. Any failure is logged as a run and reported, never raised."""
    started_at = datetime.now(UTC)
    try:
        # In a thread: fetching is blocking I/O (file, HTTP or object storage).
        data = await asyncio.to_thread(fetch_source, source, settings)
        outcome = await ingest(conn, source, data, max_delete_ratio=settings.prune_max_delete_ratio)
    except (*FETCH_ERRORS, psycopg.Error) as exc:
        print(f"{source.location}: FAILED: {exc}", file=sys.stderr)
        async with conn.transaction():
            tenant_id = await store.ensure_tenant(conn, source.tenant)
            await store.record_run(
                conn, tenant_id, source, status="failed", started_at=started_at, detail=str(exc)
            )
        return False
    print(outcome.report)
    return outcome.ok


async def _sync_once(settings: Settings, tenant: str | None) -> int:
    """Reload every source. One failing source does not stop the others."""
    failures = 0
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        sources = await store.list_sources(conn, tenant)
        await conn.commit()
        if not sources:
            print("No registered sources. Load one first with: load --tenant ...")
        for source in sources:
            failures += 0 if await _sync_source(conn, source, settings) else 1
    return failures


async def _sync(settings: Settings, args: argparse.Namespace) -> int:
    if args.interval_s is None:
        return 1 if await _sync_once(settings, args.tenant) else 0
    while True:
        try:
            failures = await _sync_once(settings, args.tenant)
            print(f"Sync done, {failures} failed. Next run in {args.interval_s} s.", flush=True)
        except psycopg.Error as exc:  # the scheduled job must outlive a bad cycle
            print(f"Sync cycle failed: {exc}. Retrying in {args.interval_s} s.", file=sys.stderr)
        await asyncio.sleep(args.interval_s)


async def _backfill(settings: Settings, args: argparse.Namespace) -> int:
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        cur = await conn.execute(
            "SELECT id, slug FROM tenants WHERE %(t)s::text IS NULL OR slug = %(t)s ORDER BY slug",
            {"t": args.tenant},
        )
        tenants = await cur.fetchall()
        if not tenants:
            print("No matching tenant.", file=sys.stderr)
            return 1
        for tenant_id, slug in tenants:
            started_at = datetime.now(UTC)
            async with conn.transaction():
                checked, changed, found = await store.rescrub(conn, tenant_id)
                await store.record_run(
                    conn,
                    tenant_id,
                    Source(slug, "backfill", "stored rows"),
                    status="backfilled",
                    started_at=started_at,
                    rows_total=checked,
                    stats=store.UpsertStats(updated=changed, unchanged=checked - changed),
                    pii_scrubbed=sum(found.values()),
                )
            detail = ", ".join(f"{n} {label}" for label, n in sorted(found.items())) or "none"
            print(f"{slug}: {checked} rows checked, {changed} rewritten. PII found: {detail}.")
    return 0


async def _sources(settings: Settings, args: argparse.Namespace) -> int:
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        for source in await store.list_sources(conn, args.tenant):
            prune = "prune" if source.prune else "keep"
            print(f"{source.tenant}\t{source.kind}\t{prune}\t{source.location}")
    return 0


async def _forget(settings: Settings, args: argparse.Namespace) -> int:
    args.prune = False
    source = _source(args, settings)
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        deleted = await store.forget_source(conn, source)
    if deleted is None:
        print(f"No such source for tenant {source.tenant}: {source.location}", file=sys.stderr)
        return 1
    print(f"Forgot {source.location}. Deleted {deleted} rows.")
    return 0


COMMANDS = {
    "load": _load,
    "sync": _sync,
    "backfill": _backfill,
    "sources": _sources,
    "forget": _forget,
}


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if getattr(args, "interval_s", None) is not None and args.interval_s < 1:
        print("--interval-s must be positive.", file=sys.stderr)
        return 2
    try:
        return asyncio.run(COMMANDS[args.command](get_settings(), args))
    except psycopg.OperationalError as exc:
        print(f"Database is not reachable: {exc}. Run: make up && make migrate", file=sys.stderr)
        return 1
    except psycopg.errors.UndefinedTable:
        print("Tables are missing. Run: make migrate", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
