#!/usr/bin/env bash
# Download the local chat model (GGUF) into models/gguf/ (ignored by git).
# Safe to re-run: an existing file is kept.
# Usage: scripts/fetch_model.sh [REPO] [FILE]
#   Defaults come from ADA_LOCAL_MODEL_REPO and ADA_LOCAL_MODEL_FILE in .env.
set -euo pipefail

cd "$(dirname "$0")/.."

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

repo="${1:-${ADA_LOCAL_MODEL_REPO:?Pass a repo or set ADA_LOCAL_MODEL_REPO in .env}}"
file="${2:-${ADA_LOCAL_MODEL_FILE:?Pass a file or set ADA_LOCAL_MODEL_FILE in .env}}"
base="${ADA_MODEL_HUB_URL:-https://huggingface.co}"
dest="models/gguf/${file}"

if [ -f "$dest" ]; then
  echo "Already have ${dest}."
  exit 0
fi

mkdir -p models/gguf
echo "Downloading ${repo}/${file} ..."
curl --fail --location --continue-at - --progress-bar \
  --output "${dest}.part" "${base}/${repo}/resolve/main/${file}"
mv "${dest}.part" "$dest"
echo "Saved ${dest} ($(du -h "$dest" | cut -f1))."
