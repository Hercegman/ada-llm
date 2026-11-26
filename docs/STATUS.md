# Status

Read this first on any machine. Update it at the end of every work session.

## Now

- Phase: 0 done. Next is Phase 1 (ingestion).
- Next step: choose the public catalogue dataset and check its license, then
  write `scripts/fetch_dataset.sh` and the CSV schema.

## Open decisions

- Dataset and license.
- Langfuse self-hosted or cloud free tier.

## Log

### 2026-11-26

- Researched the stack, wrote `docs/PLAN.md` and `docs/RESEARCH.md`.
- Phase 0: FastAPI skeleton, `/healthz`, `/readyz`, Postgres 18 + pgvector in
  Compose, tests, lint, CI, `scripts/bootstrap.sh`.
- Repo created on GitHub as private.
