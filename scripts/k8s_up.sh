#!/usr/bin/env bash
# Run the whole stack on a local Kubernetes cluster (kind).
# Builds the two images, loads them into the cluster, creates the secrets from
# .env and bff/.env, applies k8s/ and waits until everything is ready.
# Needs: docker, kind, kubectl (on PATH or in .tools/), .env from bootstrap,
#        bff/.env and bff/users.json from scripts/demo_setup.sh.
# Usage: scripts/k8s_up.sh [--delete]
#   ADA_KIND_CLUSTER   cluster name, default: ada
set -euo pipefail

cd "$(dirname "$0")/.."
export PATH="$PWD/.tools:$PATH"

cluster="${ADA_KIND_CLUSTER:-ada}"
ns="ada"

for tool in docker kind kubectl; do
  command -v "$tool" >/dev/null 2>&1 || { echo "Missing: $tool" >&2; exit 1; }
done

if [ "${1:-}" = "--delete" ]; then
  kind delete cluster --name "$cluster"
  exit 0
fi

for file in .env bff/.env bff/users.json; do
  [ -f "$file" ] || { echo "Missing $file. See the header of this script." >&2; exit 1; }
done
set -a
# shellcheck disable=SC1091
. ./.env
set +a

fresh=false
if ! kind get clusters 2>/dev/null | grep -qx "$cluster"; then
  fresh=true
  kind create cluster --name "$cluster" --config k8s/kind-cluster.yaml
fi
kubectl config use-context "kind-${cluster}" >/dev/null

echo "Building images..."
docker build -q -t ada-llm-api:dev . >/dev/null
docker build -q -t ada-llm-bff:dev bff >/dev/null
kind load docker-image ada-llm-api:dev ada-llm-bff:dev --name "$cluster"

kubectl apply -f k8s/namespace.yaml >/dev/null

# Secrets are created from local files and never written to the repo.
apply_secret() {
  kubectl -n "$ns" create secret generic "$@" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
}
apply_secret ada-secrets \
  --from-literal=ADA_DB_USER="$ADA_DB_USER" \
  --from-literal=ADA_DB_PASSWORD="$ADA_DB_PASSWORD" \
  --from-literal=ADA_DB_NAME="$ADA_DB_NAME" \
  --from-literal=ADA_GATEWAY_API_KEY="$ADA_GATEWAY_API_KEY" \
  --from-literal=ADA_LLAMA_API_KEY="$ADA_LLAMA_API_KEY" \
  --from-literal=ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY:-}"
apply_secret ada-api-env \
  --from-literal=ADA_DATABASE_URL="postgresql://${ADA_DB_USER}:${ADA_DB_PASSWORD}@db:5432/${ADA_DB_NAME}" \
  --from-literal=ADA_APP_DB_PASSWORD="$ADA_APP_DB_PASSWORD" \
  --from-literal=ADA_APP_DATABASE_URL="postgresql://ada_app:${ADA_APP_DB_PASSWORD}@db:5432/${ADA_DB_NAME}" \
  --from-literal=ADA_GATEWAY_API_KEY="$ADA_GATEWAY_API_KEY" \
  --from-literal=ADA_OTLP_ENDPOINT="${ADA_OTLP_ENDPOINT:-}" \
  --from-literal=ADA_LANGFUSE_PUBLIC_KEY="${ADA_LANGFUSE_PUBLIC_KEY:-}" \
  --from-literal=ADA_LANGFUSE_SECRET_KEY="${ADA_LANGFUSE_SECRET_KEY:-}"
apply_secret ada-bff-env --from-env-file=bff/.env
apply_secret ada-bff-users --from-file=users.json=bff/users.json

cp gateway/config.yaml k8s/gateway-config.yaml
kubectl apply -k k8s/ >/dev/null
# The image tag does not change between builds, so on a rerun the pods are
# restarted to pick up the freshly loaded images.
if [ "$fresh" = false ]; then
  kubectl -n "$ns" rollout restart deployment/api deployment/bff >/dev/null
fi

echo "Waiting for the database (first start pulls the image)..."
kubectl -n "$ns" rollout status statefulset/db --timeout=900s
echo "Waiting for the model server (first start downloads the model)..."
kubectl -n "$ns" rollout status deployment/llama --timeout=1200s
for name in redis gateway api bff; do
  kubectl -n "$ns" rollout status "deployment/${name}" --timeout=300s
done

cat <<'DONE'

Ready.
  Chat UI:   http://localhost:3080/
  Pods:      kubectl -n ada get pods
  API shell: kubectl -n ada exec -it deploy/api -- sh
  Remove:    scripts/k8s_up.sh --delete

The cluster has its own empty database. Create tenants and keys inside it, see docs/K8S.md.
DONE
