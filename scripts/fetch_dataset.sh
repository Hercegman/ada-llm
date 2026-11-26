#!/usr/bin/env bash
# Fetch a public dataset and build a catalogue CSV under data/ (ignored by git).
# Safe to re-run: downloads are cached, the CSV is rebuilt with the same content.
# Usage: scripts/fetch_dataset.sh {tvmaze|cmu} [options]    (--help lists options)
set -euo pipefail

cd "$(dirname "$0")/.."

exec uv run python -m ada_llm.datasets "$@"
