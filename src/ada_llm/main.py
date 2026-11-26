"""FastAPI application factory."""

from fastapi import FastAPI

from ada_llm import __version__
from ada_llm.api.health import router as health_router


def create_app() -> FastAPI:
    app = FastAPI(title="Ada LLM", version=__version__)
    app.include_router(health_router)
    return app


app = create_app()
