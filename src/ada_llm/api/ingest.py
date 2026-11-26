"""Upload endpoint: a tenant sends its catalogue CSV, the pipeline validates and loads it."""

import hashlib
import re
from datetime import UTC, datetime
from typing import Annotated

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from ada_llm import audit
from ada_llm.api.deps import AuthorizationHeader, SettingsDep, authenticate, tenant_connection
from ada_llm.api.search import embedder
from ada_llm.config import Settings
from ada_llm.ingest.pipeline import ingest
from ada_llm.ingest.store import Source
from ada_llm.observability.logs import get_logger
from ada_llm.retrieval.index import index_catalogue
from ada_llm.retrieval.models import Embedder
from ada_llm.retrieval.runtime import get_strategy
from ada_llm.storage import ObjectStore, make_store

router = APIRouter(prefix="/v1", tags=["ingest"])
log = get_logger("ada.ingest")
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")


def object_store(settings: SettingsDep) -> ObjectStore:
    return make_store(settings)


class IngestResponse(BaseModel):
    status: str  # loaded or rejected
    report: str
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0
    pii_scrubbed: int = 0
    stored_as: str | None = None
    indexing: str = "not needed"


async def _read_limited(request: Request, limit: int) -> bytes:
    """Read the body, but stop as soon as it is larger than allowed."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(
                status.HTTP_413_CONTENT_TOO_LARGE, f"Upload is larger than {limit} bytes."
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def _index_tenant(settings: Settings, tenant_id: int, embedding_model: Embedder) -> None:
    """Runs after the response is sent: new rows become searchable once embedded."""
    try:
        async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
            stats = await index_catalogue(
                conn, embedding_model, get_strategy(settings.chunk_strategy), tenant_id=tenant_id
            )
        log.info("index_after_upload", tenant_id=tenant_id, items=stats.items, chunks=stats.chunks)
    except (psycopg.Error, ValueError, OSError) as exc:
        log.error("index_after_upload_failed", tenant_id=tenant_id, error=type(exc).__name__)


@router.post("/ingest", responses={422: {"model": IngestResponse}})
async def upload_catalogue(
    request: Request,
    background: BackgroundTasks,
    settings: SettingsDep,
    store: Annotated[ObjectStore, Depends(object_store)],
    embedding_model: Annotated[Embedder, Depends(embedder)],
    name: Annotated[str, Query(description="Name of this catalogue file.")] = "catalogue",
    prune: Annotated[
        bool, Query(description="The file is complete: delete rows it no longer has.")
    ] = False,
    authorization: AuthorizationHeader = None,
) -> IngestResponse:
    """Body: the CSV file itself (`Content-Type: text/csv`). See docs/DATA.md for the schema."""
    context = await authenticate(settings, authorization, None)
    if not _NAME.fullmatch(name):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "name: use lowercase letters, digits and hyphens.",
        )
    data = await _read_limited(request, settings.max_upload_bytes)

    async with await tenant_connection(settings, context.tenant_id) as scoped:
        audit_id = await audit.start(scoped, context, "ingest", f"{name}, {len(data)} bytes")

    # Stored under a fixed key, so `sync` can reload it, and once more under a
    # dated key, so every upload stays available for audit.
    digest = hashlib.sha256(data).hexdigest()[:12]
    stamp = datetime.now(UTC).strftime("%Y%m%dt%H%M%Sz")
    location = f"{context.slug}/{name}.csv"
    await store.put(location, data)
    await store.put(f"{context.slug}/history/{name}-{stamp}-{digest}.csv", data)

    # Writing the catalogue needs the owner connection: the request role is read-only there.
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        outcome = await ingest(
            conn,
            Source(context.slug, "upload", location, prune),
            data,
            max_delete_ratio=settings.prune_max_delete_ratio,
        )
    async with await tenant_connection(settings, context.tenant_id) as scoped:
        await audit.finish(scoped, audit_id, outcome=outcome.status)

    response = IngestResponse(
        status=outcome.status,
        report=outcome.report,
        inserted=outcome.stats.inserted,
        updated=outcome.stats.updated,
        unchanged=outcome.stats.unchanged,
        deleted=outcome.stats.deleted,
        pii_scrubbed=sum(outcome.pii.values()),
        stored_as=location,
    )
    if not outcome.ok:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, response.model_dump())
    if outcome.stats.inserted or outcome.stats.updated:
        background.add_task(_index_tenant, settings, context.tenant_id, embedding_model)
        response.indexing = "started"
    return response
