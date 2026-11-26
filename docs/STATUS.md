# Status

Read this first on any machine. Update it at the end of every work session.

## Now

Nothing after Phase 1 is committed yet. Everything below is in the working tree.

| Phase | State | Evidence |
|---|---|---|
| 2 Retrieval | done | `docs/EVALS.md`: hybrid + rerank nDCG@10 0.868 |
| 3 Chat API | done | Live cited answer from the local model. 45 of 45 injection cases defended |
| 4 Observability, evals | mostly done | Logs, metrics, spans tested. Generation eval run once: the local model fails the gate by refusing too much. CI eval gate written, never run on GitHub |
| 5 MCP, agent | done | Claude Code answered through the three tools. Agent loop tested with a scripted model only |
| 6 Ada-mini | prepared | Dataset builder and notebook written. Nothing trained |
| 7 BFF, tenancy | done | 63 BFF tests, live login and chat through the BFF in Compose, new chat UI checked in a browser, row-level security and red-team tests |
| 8 Kubernetes, ship | in progress | Manifests and scripts written, not yet run on kind. Upload endpoint done |

Next steps, in order:

1. Run the full prompt A/B: `python -m ada_llm.evals.generation --prompts v1,v2`, write the verdict into `docs/EVALS.md`, and make the winner the default.
2. Run `scripts/k8s_up.sh` and `scripts/k8s_demo.sh` on kind and fix what breaks.
3. Embed `head` and `s600` and add the chunking comparison (about one hour of CPU).
4. Commit and push, then watch both CI workflows.

## Open decisions

- Reranker: plus 0.018 nDCG@10 for 2.4 s on CPU. Keep, shrink `rerank_top_n`
  or try a larger model.
- Local model speed: a movie question takes over a minute on CPU. Lower
  `ADA_CHAT_TOP_K` or `ADA_MAX_CONTEXT_TOKENS`, measured with the generation eval.
- Gold sets were drafted by a model. A person should review them.
- Ada-mini base: the recipe that works today is Qwen3 4B, not the Granite model
  that is served. See `docs/RESEARCH.md`.

## Needs Roko

- API key and spend limit for the hosted model (`ANTHROPIC_API_KEY` in `.env`).
  It is also the teacher for the Ada-mini training set.
- Langfuse cloud account for trace export (`ADA_OTLP_ENDPOINT` and keys).
- Running `notebooks/ada_mini_qlora.ipynb` on Colab or Kaggle.
- Making the repo public, and the demo video.
- Own UI passwords: `scripts/demo_setup.sh series-demo:sara movies-demo:marko`.

## Not verified

- Google Sheets reader: unit tested with a fake HTTP call only.
- Hosted model through the gateway: configured, never called.
- Trace export to Langfuse: configured, never sent.
- S3 upload backend: written, never run against an S3 server.
- `.github/workflows/evals.yml` and the `bff` CI job: never run on GitHub.
- The Colab notebook and the training set builder: never run end to end.
- Agent loop with a real model: only the scripted-model tests ran.
- Kubernetes manifests: validated with kustomize only.

## Deviations from the plan

- DeepEval and promptfoo are not used. The gates are deterministic checks.
  A judge model on CPU is too slow, and no hosted judge is configured.
- No MinIO: it reached end of life. Uploads use a local volume or any S3 endpoint.
- Langfuse is fed through OTLP, not its SDK. Prompt versions live in the repo.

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
- Phase 2: chunking, fastembed embeddings, pgvector HNSW, full-text with IDF
  weighting, RRF fusion, reranker, `/v1/search`, retrieval eval on an 80
  question gold set. Hybrid + rerank nDCG@10 0.868, vector 0.838, fts 0.734.
- Phase 3: versioned prompts, input and output guardrails, token budgets,
  Redis cache, gateway client, `/v1/chat` over SSE, Compose services for
  LiteLLM, llama.cpp and Redis pinned by digest.
- Phase 4: structlog, Prometheus metrics, OpenTelemetry spans, generation eval.
- Phase 5: MCP server with three tools, bounded agent loop.
- Phase 7: API keys, audit log, row-level security with a restricted role.
- Tests: 112 unit, 52 integration.

### 2026-11-26

- Researched the stack, wrote `docs/PLAN.md` and `docs/RESEARCH.md`.
- Phase 0: FastAPI skeleton, `/healthz`, `/readyz`, Postgres 18 + pgvector in
  Compose, tests, lint, CI, `scripts/bootstrap.sh`.
- Repo created on GitHub as private.
