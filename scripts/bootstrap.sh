#!/usr/bin/env bash
# First-run setup on any machine: .env, dependencies, database, tests.
# Safe to re-run. Usage: scripts/bootstrap.sh [--no-docker]
set -euo pipefail

cd "$(dirname "$0")/.."

use_docker=1
for arg in "$@"; do
  case "$arg" in
    --no-docker) use_docker=0 ;;
    -h|--help) sed -n '2,3p' "$0"; exit 0 ;;
    *) echo "Unknown argument: $arg" >&2; exit 2 ;;
  esac
done

need() {
  command -v "$1" >/dev/null 2>&1 || { echo "Missing: $1. $2" >&2; exit 1; }
}

need git "Install git."
need uv "Install: https://docs.astral.sh/uv/getting-started/installation/"
docker_cmd=(docker)
if [ "$use_docker" -eq 1 ]; then
  need docker "Install Docker, or pass --no-docker."
  if ! docker info >/dev/null 2>&1; then
    # User is not in the docker group: fall back to sudo.
    docker_cmd=(sudo docker)
    "${docker_cmd[@]}" info >/dev/null || { echo "Docker is not usable." >&2; exit 1; }
  fi
fi

if [ ! -f .env ]; then
  password="$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
  sed "s/__GENERATED_BY_BOOTSTRAP__/${password}/g" .env.example > .env
  chmod 600 .env
  echo "Created .env with a generated database password."
else
  echo ".env exists, left unchanged."
fi

echo "Installing dependencies..."
uv sync

echo "Running unit tests..."
uv run pytest -q

if [ "$use_docker" -eq 1 ]; then
  echo "Starting the database..."
  "${docker_cmd[@]}" compose up -d --wait db
  echo "Applying migrations..."
  uv run python -m ada_llm.migrate
  echo "Running integration tests..."
  uv run pytest -q -m integration
fi

cat <<'EOF'

Ready.
  make dev                      start the API with reload
  curl -s localhost:8000/readyz check readiness
  docs/STATUS.md                where the project stands and what is next
EOF
