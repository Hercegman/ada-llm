# Status

Read this first on any machine. Update it at the end of every work session.

## Now

- Phase: 1 (ingestion) done, not tagged yet. Next is Phase 2 (retrieval).
- Next step: decide the chunking per field. Movie plots have a median of
  3170 characters and a maximum of 25,000, series summaries a median of 415.
  Then pick the embedding model by benchmark and write the gold set.

## Open decisions

- Langfuse self-hosted or cloud free tier.

## Not verified

- Google Sheets reader: unit tested with a fake HTTP call only. Not run
  against a real sheet.
- CI now starts Postgres and runs the integration tests. The workflow has not
  run on GitHub yet.

## Log

### 2026-11-26 (private laptop)

- First run here. Git identity was already the GitHub noreply address.
- `scripts/bootstrap.sh` failed: user not in the `docker` group. Fixed with
  `sudo usermod -aG docker "$USER"`. Full bootstrap is green, including the
  integration test.
- Dataset decision: TVmaze (series) and CMU Movie Summary Corpus (movies),
  one tenant each. License checks are in `docs/RESEARCH.md`.
- Added `CatalogueRow` schema, TVmaze and CMU converters, synthetic package
  and availability columns, `scripts/fetch_dataset.sh`, `docs/DATA.md`.
- Fetched locally: 2826 series (10 skipped, no summary), 3000 movies.
  A second run produced identical CSV files.
- Phase 1 pipeline: CSV reader with a row-level error report, PII scrub,
  migrations, idempotent upsert with content hashes, prune, run log, Google
  Sheets reader, `sync` and `backfill` commands, Compose `sync` service.
- Loaded tenants `series-demo` (2826 rows) and `movies-demo` (3000 rows).
  Second run and sync in the container: 0 writes. A file with 5 bad rows was
  rejected with a 5-line report. Backfill: 0 rows rewritten, no PII found.
- Independent review of Phase 1 found 10 defects, all fixed with tests:
  prune is now per source with a delete-ratio guard, sync survives a bad
  source, the reader handles blank lines, Unicode separators, NUL and huge
  cells, IBAN detection no longer leaks, reports are scrubbed, backfill is
  logged, `sources` and `forget` commands added.
- Current docs for Phases 2 to 5 and 7 verified, see `docs/RESEARCH.md`.

### 2026-11-26

- Researched the stack, wrote `docs/PLAN.md` and `docs/RESEARCH.md`.
- Phase 0: FastAPI skeleton, `/healthz`, `/readyz`, Postgres 18 + pgvector in
  Compose, tests, lint, CI, `scripts/bootstrap.sh`.
- Repo created on GitHub as private.
