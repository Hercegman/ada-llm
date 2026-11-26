"""Shared request dependencies: settings, authentication and tenant-scoped connections."""

from typing import Annotated

import psycopg
import structlog
from fastapi import Depends, Header, HTTPException, status

from ada_llm import auth
from ada_llm.auth import TenantContext
from ada_llm.config import Settings, get_settings
from ada_llm.ingest.store import find_tenant

SettingsDep = Annotated[Settings, Depends(get_settings)]


def request_dsn(settings: Settings) -> str:
    """The restricted role when it is configured, so row-level security applies."""
    return settings.app_database_url or settings.database_url


async def tenant_connection(settings: Settings, tenant_id: int) -> psycopg.AsyncConnection:
    """A connection that row-level security limits to one tenant."""
    conn = await psycopg.AsyncConnection.connect(
        request_dsn(settings), connect_timeout=settings.db_connect_timeout_s
    )
    await auth.scope_to_tenant(conn, tenant_id)
    return conn


async def authenticate(
    settings: Settings, authorization: str | None, body_tenant: str | None
) -> TenantContext:
    """Resolve the caller's tenant. Raises 401, 403 or 404."""
    if not settings.auth_required:
        # Development mode only: trust the tenant named in the body.
        if not body_tenant:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "tenant is required")
        async with await psycopg.AsyncConnection.connect(
            settings.database_url, connect_timeout=settings.db_connect_timeout_s
        ) as conn:
            tenant_id = await find_tenant(conn, body_tenant)
        if tenant_id is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown tenant: {body_tenant}")
        context = TenantContext(tenant_id, body_tenant)
    else:
        token = auth.bearer_token(authorization)
        context = None
        if token:
            async with await psycopg.AsyncConnection.connect(
                request_dsn(settings), connect_timeout=settings.db_connect_timeout_s
            ) as conn:
                context = await auth.resolve_key(conn, token)
        if context is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Missing or invalid API key.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if body_tenant and body_tenant != context.slug:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "The key belongs to another tenant.")
    structlog.contextvars.bind_contextvars(tenant=context.slug)
    return context


AuthorizationHeader = Annotated[str | None, Header(alias="Authorization")]
