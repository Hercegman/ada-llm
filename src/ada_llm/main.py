"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ada_llm import __version__, mcp_server
from ada_llm.api.chat import router as chat_router
from ada_llm.api.health import router as health_router
from ada_llm.api.ingest import router as ingest_router
from ada_llm.api.search import router as search_router
from ada_llm.config import get_settings
from ada_llm.observability.logs import configure_logging
from ada_llm.observability.metrics import metrics_app
from ada_llm.observability.middleware import RequestContextMiddleware
from ada_llm.observability.tracing import configure_tracing


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(json_output=settings.log_json, level=settings.log_level)
    mcp = mcp_server.build_server(settings)
    mcp_app = mcp_server.http_app(mcp, settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # A mounted app's own lifespan never runs, so the MCP session manager
        # has to be started by the host application.
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="Ada LLM", version=__version__, lifespan=lifespan)
    app.include_router(health_router)
    app.include_router(search_router)
    app.include_router(chat_router)
    app.include_router(ingest_router)
    app.mount("/metrics", metrics_app())
    # Last: the MCP app answers /mcp and returns 404 for anything else left over.
    app.mount("/", mcp_app)
    app.add_middleware(RequestContextMiddleware)
    configure_tracing(app, settings)
    return app


app = create_app()
