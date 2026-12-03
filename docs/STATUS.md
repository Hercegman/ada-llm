# Status

Read this first on any machine. Update it at the end of every work session.

## Now

Phases 0 to 5, 7 and 8 are built and committed. What is left needs Roko's
accounts (see below) or is an open decision.

| Phase | State | Evidence |
|---|---|---|
| 2 Retrieval | done | `docs/EVALS.md`: hybrid + rerank nDCG@10 0.870, three chunking strategies compared |
| 3 Chat API | done | Live cited answer from the local model. 45 of 45 injection cases defended |
| 4 Observability, evals | mostly done | Logs, metrics, spans tested. Prompt A/B run. Eval gate runs on GitHub: retrieval gate passes, generation gate fails on the local model (answered 0.42, needs 0.70) |
| 5 MCP, agent | done | Claude Code answered through the three tools. Agent loop ran with the local model: right tools, right title |
| 6 Ada-mini | prepared | Dataset builder and notebook written. Nothing trained |
| 7 BFF, tenancy | done | 64 BFF tests, live login and chat through the BFF, row-level security and red-team tests |
| 9 Media enrichment | slice 1 built | Speech stages ran on 4 titles. Croatian WER 0.126, see `docs/EVALS.md`. LLM stages and DB index not run yet |
| 8 Kubernetes, ship | done except publishing | Whole stack ran on kind: 7 workloads ready, login, search and a chat answer through the cluster |

Next steps, in order:

0. Phase 9: an embedding model with a longer input than 128 tokens for scene
   search, English text for Croatian titles, boundary F1 for shots on two
   hand-marked titles, and an LLM judge for captions.
1. Decide what the generation gate measures in CI: the hosted model, or a
   lower `answered_rate` for the local one. Today it fails, see the log.
2. Hosted model: set `ANTHROPIC_API_KEY`, run the generation eval with `--models local,api`.
3. Phase 6: build the training set with the hosted model, run the notebook.

## Open decisions

- Chunking: `s600` scored nDCG@10 0.886 against 0.870 for `s1200` and reranks
  in half the time, for 1.8 times the chunks. The gap is small on 80
  questions. Switch the default or keep `s1200`.
- Reranker: about plus 0.02 nDCG@10 for 1.4 to 2.5 s on CPU. Keep, shrink
  `rerank_top_n` or try a larger model.
- Local model: it refuses most answerable questions (5 to 7 of 20 answered)
  and tends to keep writing after its answer. The hosted model is the fix.
- Gold sets were drafted by a model. A person should review them.
- Ada-mini base: the recipe that works today is Qwen3 4B, not the Granite model
  that is served. See `docs/RESEARCH.md`.

## Needs Roko

- API key and spend limit for the hosted model (`ANTHROPIC_API_KEY` in `.env`).
  It is also the teacher for the Ada-mini training set.
- Langfuse cloud account for trace export (`ADA_OTLP_ENDPOINT` and keys).
- Running `notebooks/ada_mini_qlora.ipynb` on Colab or Kaggle.
- Making the repo public: `gh repo edit --visibility public`, after reading
  the release check below. And the demo video.
- Own UI passwords: `scripts/demo_setup.sh series-demo:sara movies-demo:marko`,
  then `make app`.

## Not verified

- Google Sheets reader: unit tested with a fake HTTP call only.
- Hosted model through the gateway: configured, never called.
- Trace export to Langfuse: configured, never sent.
- S3 upload backend: written, never run against an S3 server.
- `.github/workflows/evals.yml`: the two steps after the generation gate (bad
  prompt check, injection suite) were skipped, so they never ran on GitHub.
- The Colab notebook and the training set builder: never run end to end.
- Kubernetes: the `catalogue-sync` CronJob started before the database was
  ready and failed once. It was not watched through a later scheduled run.

## Public release check, 2026-11-30

Verdict: nothing found that blocks `gh repo edit --visibility public`.
Visibility was not changed.

| Check | Scope | Result |
|---|---|---|
| gitleaks 8.30.1 | All history: 9 commits, 1 branch, tag `phase-1` | 0 findings |
| gitleaks 8.30.1 | 11 Actions run logs, 2 `eval-reports` artifacts | 0 findings |
| gitleaks 8.30.1 | Working tree, ignored files included | 7 findings, all in the ignored `.env` and `bff/.env`. Neither file was ever committed |
| Commit identities | Author, committer, tagger | Only the GitHub noreply address |
| Emails in history | grep | Only `example.org`, `example.co.uk`, noreply addresses |
| IP addresses in history | grep | Only `127.0.0.1`, `0.0.0.0`, and `1.1.1.1`, `2.2.2.2` as test keys of the rate limiter |
| Hostnames in history | grep on URLs and internal-looking TLDs | Only public sites, Compose service names, `*.example`, `*.test` |
| Home paths, `.env`, data, weights, binaries | History file list, largest blobs | None. Largest blob is `uv.lock`, 183 kB |
| Notebook | `notebooks/ada_mini_qlora.ipynb` | No outputs, no execution counts |
| GitHub side | Issues, PRs, releases, secrets, wiki | All empty or off |
| trufflehog | | Not run |

For Roko to judge, none is a secret:

- `docs/STATUS.md` log heading "(work laptop)" (commit `5c9add7`) and
  `docs/PLAN.md` hardware table row "Work laptop" (commit `a5646bd`) say that
  an employer machine was used. No employer is named anywhere.
- `CLAUDE.md` line 11 names the industry of the day job (OTT/IPTV), no company.
- `+385 91 234 5678` in `tests/test_pii.py`, `tests/test_integration_ingest.py`
  and a comment in `src/ada_llm/ingest/pii.py` (commit `9918559`) is a made-up
  number in a real mobile range.
- Actions logs and the two `eval-reports` artifacts become readable when the
  repo is public. They hold CI-only dummy keys and model answers with titles.

Dataset licenses, checked on the source pages:

| Dataset | License | Data in repo | Public repo allowed |
|---|---|---|---|
| TVmaze API | CC BY-SA 4.0, any purpose, credit by link | No. Derived: series half of `evals/gold/retrieval.jsonl` | Yes, with credit and ShareAlike |
| CMU Movie Summary Corpus | CC BY-SA 3.0 US by the page link. Summaries from Wikipedia, metadata from Freebase | No. Derived: movie half of `evals/gold/retrieval.jsonl` | Yes, with credit and ShareAlike |

- Fixed in this session: `README.md` and `docs/DATA.md` said no data is in the
  repo. They now mark the retrieval gold set as CC BY-SA 4.0 with credit.
- Not verified: whether the gold questions count as adapted material at all.
  They are labelled CC BY-SA to be safe. This is not legal advice.
- Model licenses were not rechecked. No weights are committed.

## Deviations from the plan

- DeepEval and promptfoo are not used. The gates are deterministic checks.
  A judge model on CPU is too slow, and no hosted judge is configured.
- No MinIO: it reached end of life. Uploads use a local volume or any S3 endpoint.
- Langfuse is fed through OTLP, not its SDK. Prompt versions live in the repo.

## Log

### 2026-12-03 (work laptop)

- Phase 9, slice 1 (speech): `src/ada_llm/media/`, docs in `docs/MEDIA.md`
  section 0. Stages probe, asr, subtitles, translate, chapters, summary,
  scenes with a stage cache keyed by file hash, config and upstream keys.
  `python -m ada_llm.media fetch|run|status|eval|index|search`.
- Sources: Tears of Steel (official en and hr subtitles), Šuma Striborova
  (LibriVox, Wikisource text as the WER reference), two Croatian speeches
  from Wikimedia Commons. All licenses in `media/sources.toml`.
- Migration `006_media.sql`: media tables with RLS. MCP tools `find_scene`,
  `get_chapters`. Scene search has its own multilingual embedding model.
- faster-whisper 1.2.1 breaks with PyAV 19 (`metadata_errors` argument
  removed). Pinned `av<16` in the `media` extra.
- VAD off by default: it dropped speech under music. Numbers in `docs/EVALS.md`.
- Bootstrapped this laptop: database up, migrations applied, integration tests
  59 passed (media ones included). `bootstrap.sh` runs a plain `uv sync`,
  which removes the `media` extra: run `uv sync --extra media` after it.
- Later the same day: hosted key set, gateway up (`docker compose --profile llm up
  -d --no-deps gateway`, the local model file is missing on this laptop). All
  LLM stages ran, chrF 56.6 for en to hr subtitles, 4 items indexed into tenant
  `media-demo`. Scene search: 3 of 4 spot checks right, cross-language query
  missed. Numbers in `docs/EVALS.md`.
- Slice 2: translated subtitles indexed with each scene (cross-language
  search), shots (ffmpeg scene score), keyframes, captions by the hosted vision
  model, one search doc per caption, migration 007 (`kind` column), scene
  search gold set (64 queries) with `eval-search`, and a local viewer
  (`python -m ada_llm.media view`). Scene search hit@1 0.719, hit@5 0.953.

### 2026-11-30 (private laptop)

- Public release check, see the section above. No history rewrite needed.
- `README.md` rewritten for a reader who does not know the project: what Ada
  is, architecture, run commands, eval results with caveats, what is not done.
- `docs/DATA.md`: CMU license version, table of what is committed.
- Ran here: `make lint test` (129 passed), `make up`, `make migrate`,
  `make test-int` (56 passed), `cd bff && npm test` (64 passed), one
  `retrieval search`. Not rerun: bootstrap, dataset and model fetch,
  `make app`, kind.

### 2026-11-30 (work laptop)

- Planned Phase 9, media enrichment: `docs/MEDIA.md`, Phase 9 in
  `docs/PLAN.md`. Media titles go into their own tenant. Not started.

### 2026-11-27 (private laptop)

- Kubernetes on kind, first real run. Three fixes: the BFF health check now
  has its own short timeout (it waited 30 s on a silent API, longer than the
  probe), the API image user has a home directory (the model download needs
  it), `scripts/k8s_up.sh` waits longer for the database image and restarts
  the pods on a rerun.
- The model server kept a prompt cache of up to 8 GB in memory (llama.cpp
  default). Turned off with `--cache-ram 0` in Compose, Kubernetes and CI.
- Eval gate on GitHub, first run: retrieval gate passed. The generation step
  failed because the model server key was not passed to the containers.
  Fixed, and the workflow now waits for one real completion before the evals.
- Eval gate, second run (53 min): no errors. Local model, prompt v1, 12
  answerable and 16 unanswerable questions: answered 0.42, cites expected
  1.00, grounded 1.00, refusal accuracy 1.00. Fails the gate on answered rate.
- Chunking comparison measured, see `docs/EVALS.md`.
- Agent loop run with the local model. Added `tidy_answer`: the sentence
  limit and "first statement wins" are enforced in code.
- Tests: 129 unit, 56 integration, 64 BFF.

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
