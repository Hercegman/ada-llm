#!/usr/bin/env bash
# Set up demo logins for the chat UI: one user per tenant.
# For each TENANT:USERNAME pair it creates an Ada API key, asks for a password,
# and writes bff/.env and bff/users.json (both ignored by git).
# Needs: database up and migrated, tenants loaded, Node for the password hash.
# Usage: scripts/demo_setup.sh TENANT:USERNAME [TENANT:USERNAME ...]
# Example: scripts/demo_setup.sh series-demo:sara movies-demo:marko
# Passwords are prompted, or read one per line from stdin when it is not a terminal.
set -euo pipefail

cd "$(dirname "$0")/.."

if [ "$#" -eq 0 ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
  sed -n '2,9p' "$0"
  exit 2
fi
command -v node >/dev/null 2>&1 || { echo "Missing: node (for the password hash)." >&2; exit 1; }
[ -d bff/node_modules ] || (cd bff && npm ci --silent)

secret() { od -An -N32 -tx1 /dev/urandom | tr -d ' \n'; }

env_file="bff/.env"
users_file="bff/users.json"
umask 077
{
  echo "# Written by scripts/demo_setup.sh. Do not commit."
  echo "BFF_JWT_SECRET=$(secret)"
  echo "BFF_SESSION_TTL_S=${BFF_SESSION_TTL_S:-3600}"
  echo "BFF_COOKIE_SECURE=${BFF_COOKIE_SECURE:-false}"
} > "$env_file"

entries=""
for pair in "$@"; do
  tenant="${pair%%:*}"
  username="${pair#*:}"
  if [ -z "$tenant" ] || [ -z "$username" ] || [ "$tenant" = "$pair" ]; then
    echo "Expected TENANT:USERNAME, got: $pair" >&2
    exit 2
  fi
  if [ -t 0 ]; then
    read -rsp "Password for ${username} (${tenant}), at least 8 characters: " password
    echo
  else
    IFS= read -r password
  fi
  hash="$(printf '%s' "$password" | (cd bff && npm run -s hash-password))"
  key="$(uv run python -m ada_llm.auth create-key --tenant "$tenant" --name "bff-${username}" 2>/dev/null)" \
    || { echo "Could not create a key. Is tenant ${tenant} loaded?" >&2; exit 1; }
  var="ADA_TENANT_$(printf '%s' "$tenant" | tr 'a-z-' 'A-Z_')_API_KEY"
  grep -q "^${var}=" "$env_file" || echo "${var}=${key}" >> "$env_file"
  entry="$(printf '  {"username": "%s", "passwordHash": "%s", "tenant": "%s", "apiKeyEnv": "%s"}' \
    "$username" "$hash" "$tenant" "$var")"
  entries="${entries:+${entries},
}${entry}"
  echo "User ${username} can log in to tenant ${tenant}."
done

printf '[\n%s\n]\n' "$entries" > "$users_file"
chmod 644 "$users_file"
echo "Wrote ${env_file} and ${users_file}. Start the stack with: make app"
