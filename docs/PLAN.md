# Ada LLM: plan

Last updated: 2026-11-30

## 1. Goal

Build one project that proves I can build, own and operate a production-style
LLM service end to end. It targets AI Engineer roles whose stack is Python and
FastAPI, RAG, evals, observability and agents.

Success means: a reviewer can clone the repo, run one command, ask Ada a
question, see a streamed and cited answer, open the trace, and read an eval
report that shows how quality, latency and cost changed between versions.

## 2. What "own LLM" means here

Two deliverables, one repo.

| Part | What it is |
|---|---|
| Ada service | The LLM system around the model: ingestion, hybrid retrieval, streaming API, guardrails, tracing, evals, MCP tools |
| Ada-mini | A small open-weight model fine-tuned with QLoRA for Ada's task, quantized, served locally, and measured against the base model and API models with the same eval harness |

Not in scope: training a foundation model from scratch. Both laptops are CPU
only, and no target role asks for it. A tiny from-scratch GPT notebook is an
optional learning stretch, not a deliverable.

## 3. Product

Ada is a data-grounded assistant for streaming (OTT) catalogue operators.

- A tenant uploads its catalogue as CSV or Google Sheets (titles, genres,
  descriptions, availability, packages).
- Users ask questions and request recommendations in plain language.
- Every claim in an answer cites the catalogue row or chunk it came from.
- Titles have media: Ada knows what is said and shown inside each video and
  can find a scene by description, cited with a time range. See
  `docs/MEDIA.md`.
- Answers stream over SSE. Ada refuses when the data does not support an answer.
- Tenants never see each other's data.

Why this domain: I know it from work, "data-grounded recommendations" is what
target roles describe, and it is multi-tenant by nature. Only public or
synthetic data is used. Nothing from any employer system goes into this repo.

## 4. Architecture

```
 Browser / CLI / MCP client
        |
        v
 BFF (TypeScript, NestJS)        auth, tenant, SSE proxy        [Phase 7]
        |
        v
 Ada API (Python, FastAPI, async)
   /v1/ingest   CSV and Sheets -> validate -> PII scrub -> upsert
   media jobs   fetch -> shots -> ASR -> chapters -> captions -> scene docs
   /v1/search   hybrid retrieval -> RRF -> rerank
   /v1/chat     prompt build -> budget -> stream (SSE) -> guardrails
   /mcp         tools: search_catalogue, get_title, recommend
        |                 |                      |
        v                 v                      v
 Postgres + pgvector   Model gateway          Langfuse + OTel
 (rows, chunks,        (LiteLLM)              (traces, scores,
  vectors, FTS,          |-- local: Ada-mini   datasets, cost)
  audit log, RLS)        |   via llama.cpp     Prometheus metrics
                         |-- API models
 Redis (cache, rate limit, job queue)
```

## 5. Decisions

| Topic | Decision | Why |
|---|---|---|
| API | FastAPI, async, dependency injection, pytest | Named in the target stack |
| Store | Postgres 18 + pgvector, HNSW index, built-in full-text search | One database for rows, vectors and audit. I already run Postgres in HA at work |
| Hybrid search | Vector top 50 + FTS top 50, Reciprocal Rank Fusion (k=60), cross-encoder rerank, top 5 to 10 to the model | Rank-based fusion needs no score normalization |
| Embeddings | Small CPU-friendly model, shortlist EmbeddingGemma and Granite 97M multilingual, picked by benchmark on my data | No GPU on either laptop |
| Gateway | LiteLLM proxy, version pinned, isolated network | Named in the target stack. One OpenAI-compatible endpoint for local and API models |
| Local serving | llama.cpp server (GGUF) | CPU is a first-class target. vLLM is GPU-first, documented only as the production option |
| Tracing and evals | OpenTelemetry spans exported over OTLP to Langfuse cloud, structlog, Prometheus | Named in the target stack. Self-hosted Langfuse needs 16 GiB, more than the laptop has |
| Eval gate | Own retrieval metrics (recall@k, MRR, nDCG), deterministic answer checks and a fixed injection suite, with thresholds in CI. DeepEval judge metrics and promptfoo generated red-teaming are deferred until a hosted judge model is available | A judge on CPU is too slow to gate a build, and an unvalidated judge is not a gate |
| Media pipeline | ffmpeg, PySceneDetect, faster-whisper, LLM chapters with a JSON schema, small VLM captions, stage cache keyed by asset hash and config hash | Idempotent and cheap to re-run. Phase 9, details in `docs/MEDIA.md` |
| Fine-tuning | QLoRA with Unsloth on a free Colab or Kaggle T4, small model in the 2B to 4B class | Fits 16 GB VRAM for free |
| Agents | MCP server built with the official Python SDK, small tool set, step and token budgets | Tool design and constrained execution matter more than a framework |
| Packaging | uv, Docker Compose first, Kubernetes (kind) manifests at the end | Compose is enough to develop. Kubernetes closes a gap in my profile |
| Object storage | Uploads behind a small interface: local volume by default, any S3-compatible service by setting | MinIO stopped publishing community images in October 2025 and reached end of life in 2026, so no server is bundled |

## 6. Requirement map

| Target requirement | Where Ada covers it | Phase |
|---|---|---|
| Python + FastAPI (async, DI, testing) | Ada API | 0, 3 |
| REST and one streaming pattern | `/v1/chat` over SSE | 3 |
| TypeScript and Node integration | NestJS BFF | 7 |
| Embedding stores, chunking, re-rank, hybrid search | Retrieval layer on pgvector | 2 |
| Prompt tooling and templates, guardrails | Versioned prompt templates, input and output checks | 3 |
| Structured logging, tracing, metrics | structlog, OpenTelemetry, Prometheus | 4 |
| Eval tooling, offline and online A/B | Langfuse datasets, DeepEval gate, prompt and model A/B | 4 |
| CSV and Sheets ingestion, schema validation, PII, backfills, scheduled jobs | Ingestion pipeline | 1 |
| Multi-stage AI pipeline: speech-to-text, vision-language model, structured LLM output | Media enrichment | 9 |
| Semantic search over unstructured content | Scene search with timecoded citations | 9 |
| MCP, agent frameworks, tool design, constrained execution | MCP server and budgeted agent loop | 5 |
| Quantization and LoRA, LLM serving | Ada-mini | 6 |
| Retrieval evals, rerankers, response grading | Eval harness | 2, 4 |
| Cost controls, token budgeting, caching | Budget module, Redis cache, gateway limits | 3 |
| Docker, Kubernetes, CI/CD, gateway, object storage | Compose, kind, GitHub Actions, LiteLLM, S3-compatible uploads | 0, 8 |
| Tenant-aware access, secrets, audit logs, red-teaming | Postgres RLS, audit table, promptfoo red-team suite | 7 |

## 7. Phases

Each phase ends with a tagged release and an entry in `docs/STATUS.md`.

### Phase 0: foundation (done 2026-11-26)

- Repo, docs, agent instructions, bootstrap script for a new machine.
- FastAPI skeleton with `/healthz` and `/readyz`, settings, tests.
- Compose with Postgres 18 + pgvector. CI with lint and tests.

Done when: `scripts/bootstrap.sh` on a clean machine ends with green tests.

### Phase 1: ingestion (done 2026-11-26)

- Pick the public dataset, write a download script. Data is never committed.
- CSV and Google Sheets readers, schema validation with clear row-level errors.
- PII detection and scrubbing before anything is stored or embedded.
- Idempotent upserts keyed by tenant and source row. Re-running changes nothing.
- Backfill command and a scheduled sync job.

Done when: two tenants are loaded from different files, a broken file is
rejected with a readable report, and a second run produces zero writes.

### Phase 2: retrieval (done 2026-11-26)

- Chunking strategy per field type, compared on the gold set.
- Embeddings, HNSW index, full-text index, RRF fusion, reranker.
- Gold set: 50 to 100 hand-written questions with the expected rows.
- Retrieval report: recall@k, MRR, nDCG for vector only, FTS only, hybrid,
  hybrid + rerank.

Done when: the report is generated by one command and hybrid + rerank beats
both single methods on the gold set.

### Phase 3: generation API

- LiteLLM gateway in Compose, one local and one API model.
- Versioned prompt templates. Answers carry citations in a fixed schema.
- `/v1/chat` streaming over SSE, with cancel on client disconnect.
- Input guardrails (prompt injection, PII) and output guardrails
  (groundedness, schema, refusal when context is empty).
- Token budget per request and per tenant, response cache.

Done when: a question returns a streamed, cited answer, and an injection test
set is refused.

### Phase 4: observability and evals

- Structured logs with request, tenant and trace ids.
- OpenTelemetry traces across API, retrieval and gateway. Prometheus metrics:
  latency per stage, tokens, cost, cache hit rate, refusals.
- Langfuse: traces, prompt versions, datasets, scores.
- CI eval gate: the build fails when faithfulness or recall drops below the
  agreed threshold.
- One offline A/B: two prompts or two models, same dataset, a written verdict.

Done when: a deliberate prompt regression is caught by CI.

### Phase 5: agent and MCP

- MCP server over Streamable HTTP with strict schemas: `search_catalogue`,
  `get_title`, `recommend`. Phase 9 adds `find_scene`, `get_chapters`,
  `get_transcript`.
- Agent loop with a step limit, a token budget, an allowlist of tools, and
  errors written so that the model can recover from them.
- Works from Claude Code and opencode as a real client.

Done when: Claude Code answers a catalogue question through Ada's MCP tools.

### Phase 6: Ada-mini

- Training set built from the gold set style: grounded answers with citations
  and correct refusals. Held-out test split, never trained on.
- QLoRA fine-tune on a free T4. Notebook and config committed, weights are not.
- Export to GGUF, quantize, serve with llama.cpp behind the gateway.
- Comparison table: base model, Ada-mini, one API model. Quality, latency,
  cost per 1k requests.

Done when: the table is in the README and reproducible from the notebook.

### Phase 7: BFF and multi-tenancy

- NestJS BFF: login, tenant resolution, SSE proxy, minimal chat UI.
- Postgres row-level security per tenant, API keys, audit log of every query.
- Red-team suite for cross-tenant leaks.

Done when: tenant A cannot retrieve tenant B's rows through any endpoint.

### Phase 8: ship

- Kubernetes manifests, tested on kind. Object storage for uploads.
- README with results, architecture, a short demo video, and a write-up of
  what broke and how it was found.
- Clean history check, then the repo goes public.

### Phase 9: media enrichment

Architecture: `docs/MEDIA.md`.

- Fetch script with a license manifest for 10 to 20 public titles.
- Stages: probe, shots, keyframes, ASR, chapters, captions, scene documents.
- Stage cache and `media_stage_runs` table. `ada media run` and `ada media status`.
- Media titles live in their own tenant (`media-demo`), next to the
  existing catalogue tenants.
- 40 to 60 "find the scene" queries with expected time ranges join the gold set.
- ASR WER on titles with official subtitles, shot boundary F1 on two titles.

Done when: all titles are enriched, a killed run resumes without redoing
finished stages, and the WER and cost per media hour are in `docs/STATUS.md`.

## 8. Order and time

Estimate, at about 8 to 10 hours per week:

| Milestone | Phases | Estimate |
|---|---|---|
| Interview-ready slice: ingest, hybrid search, streamed cited answer | 1, 2, 3 | 3 to 4 weeks |
| Measured system: traces, metrics, eval gate | 4 | 2 weeks |
| Agent, own model | 5, 6 | 3 weeks |
| BFF, tenancy, ship | 7, 8 | 3 weeks |

The slice comes first because it is what can be shown in an interview.

## 9. Hardware and cost

| Machine | CPU threads | RAM | GPU |
|---|---|---|---|
| Work laptop | 12 | 23 GB | none |
| Private laptop | 8 | 15 GB | none |

- Development and inference: CPU. Local models stay in the 2B to 4B class,
  4-bit quantized.
- Training: free Colab or Kaggle T4.
- Self-hosted Langfuse is heavy (ClickHouse, Redis, object storage). On the
  15 GB laptop use the cloud free tier or start it only when needed.
- API spend: keep a hard monthly limit at the provider. Evals run on the
  cheapest model that is good enough as a judge.

## 10. Risks

| Risk | Mitigation |
|---|---|
| Scope too wide, nothing finished | Slice first. Every phase ships something usable |
| CPU-only inference too slow for a demo | API model as default, local model shown as the cost option |
| LLM judge scores are noisy | Validate the judge against hand labels on the gold set first |
| Dataset license blocks publishing | Check the license in Phase 1, commit only download scripts |
| Gateway supply-chain reports | Pin the version, isolate the network, keep provider calls behind one interface so it can be swapped |

## 11. Interview demo (5 minutes)

1. `scripts/bootstrap.sh`, then upload a catalogue CSV.
2. Ask a question, watch the cited answer stream. Ask for a scene, click the
   citation, the player opens at that timecode.
3. Open the trace: retrieval, rerank, prompt, tokens, cost.
4. Show the eval report and the CI run that failed on a bad prompt.
5. Switch the model to Ada-mini, show the comparison table.
6. Ask the same question from Claude Code through MCP.
