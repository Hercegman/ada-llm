"""Build and refresh chunks. Idempotent: only rows without current chunks are embedded."""

from collections.abc import Callable
from dataclasses import dataclass

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector_async
from psycopg.rows import dict_row

from ada_llm.retrieval.chunking import Strategy, chunk_item
from ada_llm.retrieval.models import Embedder

# An item needs work when no chunk matches its current content hash.
STALE_SQL = """
SELECT i.id, i.tenant_id, i.content_hash, i.title, i.kind, i.genres, i.release_year, i.description
FROM catalogue_items i
WHERE (%(tenant_id)s::bigint IS NULL OR i.tenant_id = %(tenant_id)s)
  AND NOT EXISTS (
      SELECT 1 FROM catalogue_chunks c
      WHERE c.item_id = i.id AND c.strategy = %(strategy)s
        AND c.embedding_model = %(model)s AND c.item_hash = i.content_hash)
ORDER BY i.id
LIMIT %(batch)s
"""

INSERT_SQL = """
INSERT INTO catalogue_chunks
    (tenant_id, item_id, strategy, embedding_model, chunk_index, item_hash, title, body, embedding)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


@dataclass
class IndexStats:
    items: int = 0
    chunks: int = 0


async def index_catalogue(
    conn: psycopg.AsyncConnection,
    embedder: Embedder,
    strategy: Strategy,
    *,
    tenant_id: int | None = None,
    batch_items: int = 32,
    progress: Callable[[IndexStats], None] | None = None,
) -> IndexStats:
    """Chunk and embed every item that has no current chunks.

    Each batch is its own transaction, so an interrupted run resumes where it stopped.
    """
    await register_vector_async(conn)
    stats = IndexStats()
    scope = {
        "tenant_id": tenant_id,
        "strategy": strategy.name,
        "model": embedder.model,
        "batch": batch_items,
    }
    while True:
        async with conn.transaction():
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(STALE_SQL, scope)
                items = await cur.fetchall()
            if not items:
                return stats
            texts: list[str] = []
            owners: list[tuple[dict, int]] = []
            for item in items:
                pieces = chunk_item(
                    title=item["title"],
                    kind=item["kind"],
                    genres=item["genres"],
                    release_year=item["release_year"],
                    description=item["description"],
                    strategy=strategy,
                )
                for position, text in enumerate(pieces):
                    texts.append(text)
                    owners.append((item, position))
            vectors = embedder.embed_documents(texts)
            await conn.execute(
                "DELETE FROM catalogue_chunks "
                "WHERE item_id = ANY(%s) AND strategy = %s AND embedding_model = %s",
                ([item["id"] for item in items], strategy.name, embedder.model),
            )
            async with conn.cursor() as write:
                await write.executemany(
                    INSERT_SQL,
                    [
                        (
                            item["tenant_id"],
                            item["id"],
                            strategy.name,
                            embedder.model,
                            position,
                            item["content_hash"],
                            item["title"],
                            text,
                            Vector(vector),
                        )
                        for (item, position), text, vector in zip(
                            owners, texts, vectors, strict=True
                        )
                    ],
                )
        stats.items += len(items)
        stats.chunks += len(texts)
        if progress:
            progress(stats)
