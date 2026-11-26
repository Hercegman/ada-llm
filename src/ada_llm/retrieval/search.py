"""Hybrid search: vector and full-text candidates, fused by rank, then reranked.

Vector search finds text with a similar meaning even when no word matches.
Full-text search finds exact words, such as a character name, that an embedding
can blur. Each misses what the other catches, so both run and their results are
merged with Reciprocal Rank Fusion (RRF): every list gives a candidate
1 / (k + rank) points and the points are summed. Only ranks matter, so the two
incomparable score scales never have to be normalised.
"""

import asyncio
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from typing import Literal

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector_async

from ada_llm.retrieval.models import Embedder, Reranker

Mode = Literal["vector", "fts", "hybrid"]

_SCOPE = (
    "c.tenant_id = %(tenant_id)s AND c.strategy = %(strategy)s AND c.embedding_model = %(model)s"
)
_FIELDS = "c.id, c.item_id, i.source_id, i.title, i.source_url, c.chunk_index, c.body"

VECTOR_SQL = f"""
SELECT {_FIELDS}, 1 - (c.embedding <=> %(vector)s) AS score
FROM catalogue_chunks c JOIN catalogue_items i ON i.id = c.item_id
WHERE {_SCOPE}
ORDER BY c.embedding <=> %(vector)s
LIMIT %(limit)s
"""  # noqa: S608

# A question is many words. Requiring all of them (AND) would match almost nothing,
# so every stemmed word is matched on its own (OR) and the matches are scored.
#
# Postgres ranking functions have no IDF: a common word like "man" counts as much as
# a rare name. That made full-text results noisy enough to hurt the fusion. This query
# adds it: each matched word contributes its inverse document frequency, computed for
# this tenant's chunks, so rare words decide. ts_rank_cd only breaks ties.
FTS_SQL = f"""
WITH terms AS (
    SELECT DISTINCT lexeme FROM unnest(to_tsvector('english', %(text)s))
), matched AS (
    SELECT c.id, t.lexeme
    FROM terms t JOIN catalogue_chunks c ON c.tsv @@ quote_literal(t.lexeme)::tsquery
    WHERE {_SCOPE}
), frequency AS (
    SELECT lexeme, count(*) AS chunks FROM matched GROUP BY lexeme
), corpus AS (
    SELECT count(*) AS chunks FROM catalogue_chunks c WHERE {_SCOPE}
), scored AS (
    SELECT m.id,
           sum(ln(1 + (corpus.chunks - f.chunks + 0.5) / (f.chunks + 0.5))) AS score
    FROM matched m JOIN frequency f USING (lexeme), corpus
    GROUP BY m.id
    ORDER BY score DESC, m.id
    LIMIT %(limit)s
), q AS (
    SELECT string_agg(quote_literal(lexeme), ' | ')::tsquery AS query FROM terms
)
SELECT {_FIELDS}, s.score
FROM scored s
JOIN catalogue_chunks c ON c.id = s.id
JOIN catalogue_items i ON i.id = c.item_id, q
ORDER BY s.score DESC, ts_rank_cd(c.tsv, q.query, 32) DESC, c.id
"""  # noqa: S608


@dataclass
class Hit:
    chunk_id: int
    item_id: int
    source_id: str
    title: str
    source_url: str
    chunk_index: int
    text: str
    score: float
    ranks: dict[str, int] = field(default_factory=dict)  # rank per method, 1 is best


@dataclass(frozen=True)
class SearchConfig:
    strategy: str
    candidates: int = 50
    rrf_k: int = 60
    rerank_top_n: int = 30
    ef_search: int = 100


def rrf(rankings: Sequence[Sequence[Hashable]], k: int = 60) -> list[tuple[Hashable, float]]:
    """Reciprocal Rank Fusion over lists of keys, best first."""
    scores: dict[Hashable, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: (-pair[1], str(pair[0])))


def best_per_item(hits: Sequence[Hit]) -> list[Hit]:
    """Keep the best chunk of each title, in order. The answer cites titles."""
    seen: set[int] = set()
    kept: list[Hit] = []
    for hit in hits:
        if hit.item_id not in seen:
            seen.add(hit.item_id)
            kept.append(hit)
    return kept


async def _query(conn: psycopg.AsyncConnection, sql: str, params: dict, method: str) -> list[Hit]:
    cur = await conn.execute(sql, params)
    return [
        Hit(*found[:7], score=float(found[7]), ranks={method: rank})
        for rank, found in enumerate(await cur.fetchall(), start=1)
    ]


async def search(
    conn: psycopg.AsyncConnection,
    tenant_id: int,
    query: str,
    *,
    embedder: Embedder,
    config: SearchConfig,
    mode: Mode = "hybrid",
    reranker: Reranker | None = None,
    top_k: int = 10,
) -> list[Hit]:
    """Return up to top_k titles, each with its best matching chunk."""
    await register_vector_async(conn)
    scope = {
        "tenant_id": tenant_id,
        "strategy": config.strategy,
        "model": embedder.model,
        "limit": config.candidates,
    }
    lists: list[list[Hit]] = []
    vector = None
    if mode in ("vector", "hybrid"):
        # Model inference is CPU work. Run it off the event loop and outside the transaction.
        vector = Vector(await asyncio.to_thread(embedder.embed_query, query))
    async with conn.transaction():
        if vector is not None:
            # The tenant filter runs after the index scan. Iterative scan keeps
            # reading the index until enough rows of this tenant are found.
            await conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")
            await conn.execute(
                "SELECT set_config('hnsw.ef_search', %s, true)", (str(config.ef_search),)
            )
            lists.append(await _query(conn, VECTOR_SQL, {**scope, "vector": vector}, "vector"))
        if mode in ("fts", "hybrid"):
            lists.append(await _query(conn, FTS_SQL, {**scope, "text": query}, "fts"))

    by_chunk: dict[int, Hit] = {}
    for hits in lists:
        for hit in hits:
            if hit.chunk_id in by_chunk:
                by_chunk[hit.chunk_id].ranks.update(hit.ranks)
            else:
                by_chunk[hit.chunk_id] = hit
    if len(lists) == 1:
        ordered = lists[0]
    else:
        fused = rrf([[hit.chunk_id for hit in hits] for hits in lists], config.rrf_k)
        ordered = []
        for chunk_id, score in fused:
            hit = by_chunk[chunk_id]  # type: ignore[index]
            hit.score = score
            ordered.append(hit)

    if reranker is not None and ordered:
        head = ordered[: config.rerank_top_n]
        scores = await asyncio.to_thread(reranker.score, query, [hit.text for hit in head])
        for hit, score in zip(head, scores, strict=True):
            hit.score = score
        ordered = sorted(head, key=lambda hit: -hit.score)
    return best_per_item(ordered)[:top_k]
