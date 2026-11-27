FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS build
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim-bookworm
# The home directory is needed: the model download library keeps its cache and logs there.
RUN useradd --system --create-home --uid 10001 ada
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"
USER ada
EXPOSE 8000
CMD ["uvicorn", "ada_llm.main:app", "--host", "0.0.0.0", "--port", "8000"]
