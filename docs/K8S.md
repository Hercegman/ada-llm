# Kubernetes

The same stack as Compose, on a local cluster made with kind (Kubernetes in
Docker). Manifests are plain YAML in `k8s/`, applied with kustomize.

## Run

```bash
scripts/bootstrap.sh                          # .env with generated secrets
scripts/demo_setup.sh series-demo:sara movies-demo:marko   # logins for the UI
uv run python -m ada_llm.evals.corpus --rows 400            # small demo catalogue
scripts/k8s_up.sh                             # cluster, images, secrets, manifests
scripts/k8s_demo.sh series-demo=data/eval/tvmaze.csv movies-demo=data/eval/cmu.csv
# open http://localhost:3080/
scripts/k8s_up.sh --delete                    # remove the cluster
```

`kind` and `kubectl` are looked up on `PATH` and in `.tools/`.

## What runs

| Workload | Kind | Notes |
|---|---|---|
| `db` | StatefulSet | Postgres 18 with pgvector, own volume |
| `redis` | Deployment | Response cache, memory only |
| `llama` | Deployment | llama.cpp. An init container downloads the model file once into a volume |
| `gateway` | Deployment | LiteLLM, image pinned by digest, config from `gateway/config.yaml` |
| `api` | Deployment | An init container applies migrations before the API starts |
| `catalogue-sync` | CronJob | Reloads registered sources every hour |
| `bff` | Deployment | Chat UI and login, NodePort 30080 mapped to host port 3080 |

## Choices

- Secrets are created by `scripts/k8s_up.sh` from `.env` and `bff/.env`. No
  secret is stored in the repo or in a manifest.
- Liveness and readiness are separate: `/healthz` says the process runs,
  `/readyz` says the database is reachable. A pod that cannot reach the
  database is taken out of rotation, not restarted.
- NetworkPolicy: ingress is denied by default. The BFF is the only entry
  point, the API accepts the BFF, the model server accepts only the gateway.
- Every container has memory limits and requests. The API and BFF run as
  non-root without privilege escalation.
- Images are built locally and loaded with `kind load`. A real cluster would
  pull them from a registry by digest.

## Limits

- One replica of everything. The API keeps models in memory and a data volume,
  so scaling it out needs shared object storage for uploads first
  (`ADA_S3_ENDPOINT`).
- The model server is the slow part on CPU. Give `MODEL_THREADS` in
  `k8s/config.env` as many cores as the node can spare.
- NetworkPolicy drops packets silently, so a caller of a blocked or not yet
  ready service waits for its own timeout. Health checks must use a timeout
  shorter than the probe: `BFF_HEALTH_TIMEOUT_MS`.
- Verified on kind v0.33.0 on 2026-11-27: all workloads ready, login page,
  search and one chat answer through the cluster, the gateway cannot reach
  the API. Not watched: a later run of the `catalogue-sync` CronJob.
