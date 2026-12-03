"""Load enriched media into Postgres and search its scenes.

Loading replaces everything stored for one title in a single transaction, so a
reader never sees half of an old and half of a new version. Scene search is the
same idea as catalogue search: vector and full-text candidates fused with RRF.
"""

import asyncio
import json
from dataclasses import dataclass
from typing import Any

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector_async

from ada_llm.media.scenes import scene_text
from ada_llm.media.sources import MediaSource
from ada_llm.media.types import SceneDoc
from ada_llm.retrieval.models import Embedder
from ada_llm.retrieval.search import rrf


async def load_asset(
    conn: psycopg.AsyncConnection,
    tenant_id: int,
    source: MediaSource,
    *,
    sha256: str,
    data: dict[str, Any],
    stage_keys: dict[str, str],
    embedder: Embedder,
) -> int:
    """Store one enriched title. `data` holds the probe, asr, chapters, summary
    and scenes stage outputs. Returns the asset id."""
    await register_vector_async(conn)
    scenes = [SceneDoc(**s) for s in data["scenes"]]
    texts = [scene_text(source.title, s) for s in scenes]
    vectors = await asyncio.to_thread(embedder.embed_documents, texts)
    summary = data.get("summary") or {}
    async with conn.transaction():
        cur = await conn.execute(
            "INSERT INTO media_assets (tenant_id, source_id, title, language, duration_s, "
            "summary, keywords, page_url, license, attribution, sha256, stage_keys) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, source_id) DO UPDATE SET title = EXCLUDED.title, "
            "language = EXCLUDED.language, duration_s = EXCLUDED.duration_s, "
            "summary = EXCLUDED.summary, keywords = EXCLUDED.keywords, "
            "page_url = EXCLUDED.page_url, license = EXCLUDED.license, "
            "attribution = EXCLUDED.attribution, sha256 = EXCLUDED.sha256, "
            "stage_keys = EXCLUDED.stage_keys, indexed_at = now() RETURNING id",
            (
                tenant_id,
                source.id,
                source.title,
                data["asr"]["language"],
                data["probe"]["duration_s"],
                summary.get("summary", ""),
                summary.get("keywords", []),
                source.page_url,
                source.license,
                source.attribution,
                sha256,
                json.dumps(stage_keys),
            ),
        )
        asset_id = (await cur.fetchone())[0]  # type: ignore[index]
        for table in ("media_chapters", "media_segments", "media_scenes"):
            await conn.execute(f"DELETE FROM {table} WHERE asset_id = %s", (asset_id,))  # noqa: S608
        async with conn.cursor() as write:
            await write.executemany(
                "INSERT INTO media_chapters (asset_id, tenant_id, idx, start_s, end_s, title, "
                "summary) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [
                    (asset_id, tenant_id, i, c["start"], c["end"], c["title"], c["summary"])
                    for i, c in enumerate(data.get("chapters", []))
                ],
            )
            await write.executemany(
                "INSERT INTO media_segments (asset_id, tenant_id, idx, start_s, end_s, text) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [
                    (asset_id, tenant_id, i, s["start"], s["end"], s["text"])
                    for i, s in enumerate(data["asr"]["segments"])
                ],
            )
            await write.executemany(
                "INSERT INTO media_scenes (asset_id, tenant_id, idx, start_s, end_s, chapter, "
                "body, kind, embedding_model, embedding) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        asset_id,
                        tenant_id,
                        i,
                        s.start,
                        s.end,
                        s.chapter,
                        text,
                        s.kind,
                        embedder.model,
                        Vector(vector),
                    )
                    for i, (s, text, vector) in enumerate(zip(scenes, texts, vectors, strict=True))
                ],
            )
    return asset_id


@dataclass
class SceneHit:
    scene_id: int
    source_id: str
    title: str
    start_s: float
    end_s: float
    chapter: str
    text: str
    kind: str
    score: float


_FIELDS = "s.id, a.source_id, a.title, s.start_s, s.end_s, s.chapter, s.body, s.kind"
_SCOPE = "s.tenant_id = %(tenant_id)s AND s.embedding_model = %(model)s"

VECTOR_SQL = f"""
SELECT {_FIELDS}, 1 - (s.embedding <=> %(vector)s) AS score
FROM media_scenes s JOIN media_assets a ON a.id = s.asset_id
WHERE {_SCOPE}
ORDER BY s.embedding <=> %(vector)s
LIMIT %(limit)s
"""  # noqa: S608

# Any query word may match (OR). ts_rank_cd rewards scenes where several words
# match close together.
FTS_SQL = f"""
WITH q AS (
    SELECT nullif(string_agg(quote_literal(lexeme), ' | '), '')::tsquery AS query
    FROM unnest(to_tsvector('simple', %(text)s))
)
SELECT {_FIELDS}, ts_rank_cd(s.tsv, q.query, 32) AS score
FROM media_scenes s JOIN media_assets a ON a.id = s.asset_id, q
WHERE {_SCOPE} AND q.query IS NOT NULL AND s.tsv @@ q.query
ORDER BY score DESC, s.id
LIMIT %(limit)s
"""  # noqa: S608


async def search_scenes(
    conn: psycopg.AsyncConnection,
    tenant_id: int,
    query: str,
    *,
    embedder: Embedder,
    top_k: int = 5,
    candidates: int = 30,
    rrf_k: int = 60,
) -> list[SceneHit]:
    await register_vector_async(conn)
    vector = Vector(await asyncio.to_thread(embedder.embed_query, query))
    scope = {"tenant_id": tenant_id, "model": embedder.model, "limit": candidates}
    lists: list[list[SceneHit]] = []
    async with conn.transaction():
        await conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")
        for sql, params in ((VECTOR_SQL, {"vector": vector}), (FTS_SQL, {"text": query})):
            cur = await conn.execute(sql, {**scope, **params})
            lists.append([SceneHit(*row[:8], score=float(row[8])) for row in await cur.fetchall()])
    by_id = {hit.scene_id: hit for hits in lists for hit in hits}
    fused = rrf([[hit.scene_id for hit in hits] for hits in lists], rrf_k)
    out = []
    for scene_id, score in fused[:top_k]:
        hit = by_id[scene_id]  # type: ignore[index]
        hit.score = round(score, 5)
        out.append(hit)
    return out
