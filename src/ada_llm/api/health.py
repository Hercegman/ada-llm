"""Liveness and readiness endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from ada_llm import __version__
from ada_llm.config import Settings, get_settings
from ada_llm.db import DatabaseStatus, probe_database

router = APIRouter(tags=["health"])

SettingsDep = Annotated[Settings, Depends(get_settings)]


async def database_status(settings: SettingsDep) -> DatabaseStatus:
    return await probe_database(settings.database_url, settings.db_connect_timeout_s)


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Process is up. Does not touch dependencies."""
    return {"status": "ok", "version": __version__}


@router.get("/readyz")
async def readyz(
    db: Annotated[DatabaseStatus, Depends(database_status)], response: Response
) -> dict[str, object]:
    """Ready to serve: database reachable and pgvector installed."""
    ready = db.reachable and db.pgvector is not None
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ready" if ready else "not_ready", "database": db.model_dump()}
