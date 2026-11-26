#!/usr/bin/env bash
# Load demo data into the kind cluster started by scripts/k8s_up.sh.
# The cluster has its own database, so this loads the small eval corpus, builds
# the search index and replaces the BFF's tenant keys with keys made in the cluster.
# Needs: data/eval/*.csv (python -m ada_llm.evals.corpus), bff/.env, bff/users.json.
# Usage: scripts/k8s_demo.sh TENANT=FILE [TENANT=FILE ...]
# Example: scripts/k8s_demo.sh series-demo=data/eval/tvmaze.csv movies-demo=data/eval/cmu.csv
set -euo pipefail

cd "$(dirname "$0")/.."
export PATH="$PWD/.tools:$PATH"
ns="ada"

if [ "$#" -eq 0 ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
  sed -n '2,7p' "$0"
  exit 2
fi

pod="$(kubectl -n "$ns" get pod -l app=api -o jsonpath='{.items[0].metadata.name}')"
in_api() { kubectl -n "$ns" exec "$pod" -c api -- "$@"; }

in_api mkdir -p /data/catalogue
keys="$(mktemp)"
trap 'rm -f "$keys"' EXIT
grep -v '_API_KEY=' bff/.env > "$keys"

for pair in "$@"; do
  tenant="${pair%%=*}"
  file="${pair#*=}"
  [ -f "$file" ] || { echo "No such file: $file" >&2; exit 1; }
  name="$(basename "$file")"
  kubectl -n "$ns" cp "$file" "${pod}:/data/catalogue/${name}" -c api
  in_api python -m ada_llm.ingest load --tenant "$tenant" --csv "/data/catalogue/${name}" --prune
  key="$(in_api python -m ada_llm.auth create-key --tenant "$tenant" --name bff 2>/dev/null)"
  var="ADA_TENANT_$(printf '%s' "$tenant" | tr 'a-z-' 'A-Z_')_API_KEY"
  echo "${var}=${key}" >> "$keys"
done

echo "Building the search index (embedding on CPU, a few minutes)..."
in_api python -m ada_llm.retrieval index | tail -1

kubectl -n "$ns" create secret generic ada-bff-env --from-env-file="$keys" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl -n "$ns" rollout restart deployment/bff >/dev/null
kubectl -n "$ns" rollout status deployment/bff --timeout=120s
echo "Done. Log in at http://localhost:3080/ with a user from bff/users.json."
