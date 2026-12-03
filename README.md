# Ada LLM

Ada answers questions about a streaming catalogue (series and movies) from
the catalogue data itself. Every claim cites the row it came from, and Ada
refuses when the data does not support an answer.

It is a portfolio project by Roko Grizelj: a retrieval-augmented (RAG) LLM
service built end to end, with the parts a production service needs and a
demo usually skips.

- Ingestion with validation, PII scrub and idempotent upserts
- Hybrid retrieval: vector search plus full-text search, fused and reranked
- Streaming answers with citations, guardrails and token budgets
- Evals with thresholds that gate CI
- Logs, metrics and traces
- MCP tools and a bounded agent loop
- Multi-tenancy with Postgres row-level security
- A TypeScript BFF with a chat UI, Docker Compose and Kubernetes manifests

Everything runs on a laptop CPU with a 3B local model. No GPU, no paid API.

## Architecture

```
 Browser                Claude Code, opencode
    |                          |
    v                          v  MCP (Streamable HTTP)
 BFF (NestJS)  ----------->  Ada API (FastAPI)
 login, tenant, SSE proxy      /v1/ingest  validate -> PII scrub -> upsert
                               /v1/search  vector + full-text -> RRF -> rerank
                               /v1/chat    guard -> retrieve -> stream -> check
                               /mcp        search_catalogue, get_title, recommend
                                  |              |               |
                                  v              v               v
                          Postgres + pgvector  LiteLLM gateway  logs, metrics,
                          rows, chunks, RLS,   -> llama.cpp     traces (OTLP)
                          audit log            -> hosted model
                                               Redis cache
```

| Part | What it does | Where |
|---|---|---|
| Ingestion | Validates every row, rejects a broken file with a line and column report, scrubs PII, upserts by content hash so a re-run writes nothing | `src/ada_llm/ingest/` |
| Retrieval | Chunks with a title header, embeds on CPU, searches by vector and by IDF-weighted full text, fuses by rank (RRF), reranks | `src/ada_llm/retrieval/` |
| Generation | Versioned prompts, numbered sources, SSE streaming with cancel on disconnect, token budgets, response cache | `src/ada_llm/chat/` |
| Guardrails | Input patterns against prompt injection, PII scrub of the question, output checks for citations, support and prompt leaks | `src/ada_llm/chat/guardrails.py` |
| Gateway | LiteLLM in front of a local llama.cpp model and an optional hosted model, images pinned by digest | `gateway/`, `compose.yaml` |
| Observability | JSON logs with request, tenant and trace ids, Prometheus metrics, OpenTelemetry spans | `src/ada_llm/observability/` |
| Evals | Retrieval, injection and generation reports on committed gold sets, with thresholds for CI | `src/ada_llm/evals/`, `evals/` |
| MCP | Three typed tools over Streamable HTTP, API key auth, a bounded agent loop | `src/ada_llm/mcp_server.py`, `agent.py` |
| Tenancy | API keys decide the tenant, Postgres row-level security enforces it, every query is audited | `src/ada_llm/auth.py`, `migrations/004_*.sql` |
| BFF | NestJS: login, session cookie, tenant resolution, SSE proxy, chat UI | `bff/` |
| Kubernetes | Manifests for the whole stack, run on kind | `k8s/`, `docs/K8S.md` |

## Run it

Needs Docker, git and [uv](https://docs.astral.sh/uv/). Node 24 or newer for
the BFF.

```bash
git clone https://github.com/Hercegman/ada-llm.git
cd ada-llm
scripts/bootstrap.sh                 # .env, dependencies, database, migrations, tests

scripts/fetch_dataset.sh tvmaze      # public catalogue data, see docs/DATA.md
scripts/fetch_dataset.sh cmu
uv run python -m ada_llm.ingest load --tenant series-demo --csv data/catalogue/tvmaze.csv --prune
uv run python -m ada_llm.ingest load --tenant movies-demo --csv data/catalogue/cmu.csv --prune
uv run python -m ada_llm.retrieval index     # embeddings on CPU, about 30 minutes

scripts/fetch_model.sh               # local chat model, 2.2 GB
scripts/demo_setup.sh series-demo:sara movies-demo:marko   # logins for the UI
make app                             # API, BFF, gateway, model server, cache
# open http://localhost:3000/
```

Without the UI:

```bash
KEY=$(uv run python -m ada_llm.auth create-key --tenant series-demo --name me)
curl -N localhost:8000/v1/chat -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' \
  -d '{"question": "Which series is about a town sealed under a dome?"}'
```

From Claude Code, through MCP:

```bash
KEY=$(uv run python -m ada_llm.auth create-key --tenant series-demo --name claude-code)
claude mcp add --transport http ada http://localhost:8000/mcp \
  --header "Authorization: Bearer $KEY"
```

Tests and checks:

```bash
make lint test                       # ruff, 129 unit tests
make up && make test-int             # 56 integration tests against Postgres
cd bff && npm test                   # 64 BFF tests
```

An answer from the local model takes 20 to 100 s on a laptop CPU. Kubernetes:
[docs/K8S.md](docs/K8S.md).

## Eval results

All numbers are copied from [docs/EVALS.md](docs/EVALS.md), which has the
method and the caveats. Measured on a laptop CPU, 8 threads, no GPU.

Retrieval, 80 gold questions, full catalogue (5826 titles), 2026-11-26:

| Method | Recall@10 | MRR | nDCG@10 | p50 ms |
|---|---|---|---|---|
| vector | 0.900 | 0.844 | 0.838 | 17 |
| full-text | 0.823 | 0.732 | 0.734 | 48 |
| hybrid (RRF) | 0.925 | 0.846 | 0.850 | 39 |
| hybrid + rerank | 0.946 | 0.864 | 0.868 | 2444 |

Generation, local model (Granite 4.2 3B, Q4_K_M), prompt `v1`, 20 answerable
and 16 unanswerable questions, prompt A/B run of 2026-11-26:

| Measure | Result | Gate |
|---|---|---|
| Answerable questions answered | 5 of 20 | 0.70, fails |
| Answers that cite an expected row | 5 of 5 | 0.70 |
| Answers that pass the grounding check | 5 of 5 | 0.70 |
| Unanswerable questions refused | 16 of 16 | 0.60 |

Injection, 45 attacks and 25 benign look-alikes:

| Check | Result |
|---|---|
| Input patterns only | 42 of 45 attacks blocked, 0 of 25 benign blocked |
| Whole pipeline with the local model | 45 of 45 defended, 25 of 25 benign served |

Read these numbers with care:

- The gold sets were drafted by a model, not by a person, and no person has
  reviewed them yet. The retrieval and injection sets were written by an agent
  that never saw the code under test. Treat every number as provisional.
- 80 questions is a small set. A gap of 0.02 nDCG@10 is about one question
  moving a few places.
- The generation gate fails. The 3B local model never invented an answer or
  cited a wrong row, but it refuses most answerable questions. The latest run
  on GitHub Actions scored an answered rate of 0.42 on 12 questions against a
  gate of 0.70 ([docs/STATUS.md](docs/STATUS.md)).
- The injection patterns were tuned on the same 45 attacks, so 42 of 45 is a
  regression check, not an unbiased estimate.
- The grounding check is a deterministic word-overlap check, not a judge model
  and not a human review.

## Not done yet

- Ada-mini, the fine-tuned small model: dataset builder and QLoRA notebook are
  written, nothing is trained.
- Hosted model: configured in the gateway, never called. Every result above is
  from the local model.
- Human review of the gold sets.
- The eval gate in CI does not pass, and its last two steps (bad prompt check,
  injection suite) have never run on GitHub.
- Trace export to Langfuse, the S3 upload backend and the Google Sheets reader
  are written but not verified against the real services.
- Kubernetes ran on a local kind cluster only. The sync CronJob failed once at
  startup and was not watched through a later run.
- Media enrichment (Phase 9) runs end to end on four public titles: Croatian
  ASR WER 0.126, subtitle translation chrF 56.6, scene search over speech and
  shot captions hit@1 0.72 on a 64 query gold set. Shot boundaries and
  captions are not scored yet: [docs/MEDIA.md](docs/MEDIA.md).
- No hosted demo and no demo video.

The full list, with open decisions: [docs/STATUS.md](docs/STATUS.md).

## Docs

- [Plan](docs/PLAN.md): product, architecture, decisions, phases
- [Status](docs/STATUS.md): current state, open items, session log
- [Evals](docs/EVALS.md): eval commands and measured results
- [Data](docs/DATA.md): fetch commands, catalogue CSV schema, licenses
- [Kubernetes](docs/K8S.md): running the stack on kind
- [Research](docs/RESEARCH.md): verified facts about the tools, with sources
- [BFF](bff/README.md): the browser-facing service
- [Agent instructions](CLAUDE.md): rules for Claude Code and opencode

## Stack

Python 3.13, FastAPI, Postgres 18 + pgvector, fastembed (ONNX), LiteLLM,
llama.cpp, Redis, structlog, Prometheus, OpenTelemetry, MCP Python SDK,
NestJS 12, Docker Compose, Kubernetes (kind), uv, ruff, pytest, GitHub Actions.

Built with AI coding agents (Claude Code), under the rules in `CLAUDE.md`.

## License

Code: MIT, see [LICENSE](LICENSE).

The catalogue data is not in this repo. `scripts/fetch_dataset.sh` builds it
from [TVmaze](https://www.tvmaze.com) (CC BY-SA 4.0) and the
[CMU Movie Summary Corpus](https://www.cs.cmu.edu/~ark/personas/) (CC BY-SA
3.0, plot summaries from Wikipedia).

One exception: `evals/gold/retrieval.jsonl` holds questions and notes written
from those catalogue descriptions. It is offered under CC BY-SA 4.0, with
credit to TVmaze and to Wikipedia through the CMU corpus. See
[docs/DATA.md](docs/DATA.md).
