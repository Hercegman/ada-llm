.PHONY: setup up down dev test test-int lint fmt app migrate sync

# Falls back to sudo when the user is not in the docker group.
DOCKER ?= $(shell docker info >/dev/null 2>&1 && echo docker || echo sudo docker)

setup:
	scripts/bootstrap.sh

up:
	$(DOCKER) compose up -d --wait db

migrate:
	uv run python -m ada_llm.migrate

sync:
	$(DOCKER) compose --profile sync up -d --build sync

down:
	$(DOCKER) compose --profile app --profile sync down

dev:
	uv run uvicorn ada_llm.main:app --reload --port $${ADA_API_PORT:-8000}

app:
	$(DOCKER) compose --profile app up -d --build --wait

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
