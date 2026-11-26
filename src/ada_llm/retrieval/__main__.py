"""CLI for retrieval.

index   chunk and embed catalogue rows that have no current chunks
search  run one query and print the hits
"""

import argparse
import asyncio
import sys
import time

import psycopg

from ada_llm.config import Settings, get_settings
from ada_llm.ingest.store import find_tenant
from ada_llm.retrieval.index import IndexStats, index_catalogue
from ada_llm.retrieval.runtime import get_strategy, make_embedder, make_reranker, search_config
from ada_llm.retrieval.search import search


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ada_llm.retrieval",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    index = sub.add_parser("index", help="build missing chunks")
    index.add_argument("--tenant", help="only this tenant")
    index.add_argument("--strategy", help="default: ADA_CHUNK_STRATEGY")
    index.add_argument("--model", help="embedding model, default: ADA_EMBEDDING_MODEL")
    index.add_argument("--batch-items", type=int, default=32)

    query = sub.add_parser("search", help="run one query")
    query.add_argument("--tenant", required=True)
    query.add_argument("query")
    query.add_argument("--mode", choices=["vector", "fts", "hybrid"], default="hybrid")
    query.add_argument("--no-rerank", action="store_true")
    query.add_argument("--top-k", type=int, default=5)
    query.add_argument("--strategy", help="default: ADA_CHUNK_STRATEGY")
    return parser


async def _tenant_id(conn: psycopg.AsyncConnection, slug: str | None) -> int | None:
    if slug is None:
        return None
    tenant_id = await find_tenant(conn, slug)
    if tenant_id is None:
        raise SystemExit(f"No such tenant: {slug}")
    return tenant_id


async def _index(settings: Settings, args: argparse.Namespace) -> int:
    strategy = get_strategy(args.strategy or settings.chunk_strategy)
    embedder = make_embedder(settings, args.model)
    started = time.monotonic()

    def progress(stats: IndexStats) -> None:
        rate = stats.chunks / max(time.monotonic() - started, 0.001)
        print(f"  {stats.items} items, {stats.chunks} chunks, {rate:.1f} chunks/s", flush=True)

    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        tenant_id = await _tenant_id(conn, args.tenant)
        await conn.commit()
        stats = await index_catalogue(
            conn,
            embedder,
            strategy,
            tenant_id=tenant_id,
            batch_items=args.batch_items,
            progress=progress,
        )
    print(
        f"Indexed {stats.items} items as {stats.chunks} chunks "
        f"({strategy.name}, {embedder.model}) in {time.monotonic() - started:.0f} s."
    )
    return 0


async def _search(settings: Settings, args: argparse.Namespace) -> int:
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        tenant_id = await _tenant_id(conn, args.tenant)
        await conn.commit()
        hits = await search(
            conn,
            tenant_id,  # type: ignore[arg-type]
            args.query,
            embedder=make_embedder(settings),
            config=search_config(settings, args.strategy),
            mode=args.mode,
            reranker=None if args.no_rerank else make_reranker(settings),
            top_k=args.top_k,
        )
    for position, hit in enumerate(hits, start=1):
        ranks = ", ".join(f"{name} #{rank}" for name, rank in sorted(hit.ranks.items()))
        print(f"{position}. [{hit.source_id}] {hit.title}  score {hit.score:.3f}  ({ranks})")
        print(f"   {hit.text[:160].replace(chr(10), ' ')}...")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    command = {"index": _index, "search": _search}[args.command]
    try:
        return asyncio.run(command(get_settings(), args))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except psycopg.OperationalError as exc:
        print(f"Database is not reachable: {exc}. Run: make up && make migrate", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
