.PHONY: setup up down dev test test-int lint fmt app migrate sync llm eval-retrieval

# Falls back to sudo when the user is not in the docker group.
DOCKER ?= $(shell docker info >/dev/null 2>&1 && echo docker || echo sudo docker)

setup:
	scripts/bootstrap.sh

up:
	$(DOCKER) compose up -d --wait db

migrate:
	uv run python -m ada_llm.migrate

# Gateway, local model and cache. Needs the model file: scripts/fetch_model.sh
llm:
	$(DOCKER) compose --profile llm up -d --wait redis llama gateway

eval-retrieval:
	uv run python -m ada_llm.evals.retrieval

sync:
	$(DOCKER) compose --profile sync up -d --build sync

down:
	$(DOCKER) compose --profile app --profile sync --profile llm down

dev:
	uv run uvicorn ada_llm.main:app --reload --port $${ADA_API_PORT:-8000}

# The whole stack: API, BFF, gateway, local model, cache.
app:
	$(DOCKER) compose --profile app --profile llm up -d --build --wait

test:
	uv run pytest

test-int:
	uv run pytest -m integration

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .
