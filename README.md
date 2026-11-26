# Ada LLM

A data-grounded LLM service built end to end: ingestion, hybrid retrieval,
streaming answers with citations, guardrails, tracing, evals, MCP tools and
multi-tenancy. Ada-mini, a small model fine-tuned for the same task, is
prepared for Phase 6.

Ada answers questions about a streaming catalogue. Every claim cites the row
it came from, and Ada refuses when the data does not support an answer.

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

## Status

| Phase | Scope | State |
|---|---|---|
| 0 | Repo, API skeleton, database, CI | done |
| 1 | CSV and Sheets ingestion, validation, PII | done |
| 2 | Hybrid retrieval, rerank, retrieval evals | done |
| 3 | Streaming chat API, guardrails, budgets | done |
| 4 | Tracing, metrics, evals, CI gate | built, see notes |
| 5 | MCP server and agent loop | built, see notes |
| 6 | Ada-mini: QLoRA fine-tune, quantize, serve | prepared, not trained |
| 7 | TypeScript BFF, multi-tenancy, audit | done |
| 8 | Kubernetes, write-up, public release | manifests written |

What is measured, what is not verified and what is still open:
[docs/STATUS.md](docs/STATUS.md).

## Results

Measured on a laptop CPU (8 threads, no GPU). Details and method:
[docs/EVALS.md](docs/EVALS.md).

| What | Result |
|---|---|
| Retrieval, 80 gold questions, nDCG@10 | hybrid + rerank 0.868, vector 0.838, full-text 0.734 |
| Retrieval, recall@10 | hybrid + rerank 0.946 |
| Ingestion, second run of the same file | 0 writes |
| Injection guardrail, 45 attacks, patterns only | 42 blocked, 0 of 25 benign blocked |

## Quick start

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

## How it works

| Part | What it does | Where |
|---|---|---|
| Ingestion | Validates every row, rejects a broken file with a line and column report, scrubs PII, upserts by content hash so a re-run writes nothing | `src/ada_llm/ingest/` |
| Retrieval | Chunks with a title header, embeds on CPU, searches by vector and by IDF-weighted full text, fuses by rank, reranks | `src/ada_llm/retrieval/` |
| Generation | Versioned prompts, numbered sources, SSE streaming with cancel on disconnect, token budgets, response cache | `src/ada_llm/chat/` |
| Guardrails | Input patterns against prompt injection, PII scrub of the question, output checks for citations, support and prompt leaks | `src/ada_llm/chat/guardrails.py` |
| Gateway | LiteLLM in front of a local llama.cpp model and an optional hosted model, images pinned by digest | `gateway/`, `compose.yaml` |
| Observability | JSON logs with request, tenant and trace ids, Prometheus metrics for latency, tokens, cost and refusals, OpenTelemetry spans | `src/ada_llm/observability/` |
| Evals | Retrieval, injection and generation reports on committed gold sets, with thresholds for CI | `src/ada_llm/evals/`, `evals/` |
| MCP | Three typed tools over Streamable HTTP, API key auth, a bounded agent loop | `src/ada_llm/mcp_server.py`, `agent.py` |
| Tenancy | API keys decide the tenant, Postgres row-level security enforces it, every query is audited | `src/ada_llm/auth.py`, `migrations/004_*.sql` |
| BFF | NestJS: login, session cookie, tenant resolution, SSE proxy, chat UI | `bff/` |
| Kubernetes | Manifests for the whole stack, tested on kind | `k8s/`, `docs/K8S.md` |

## Use it from Claude Code

```bash
KEY=$(uv run python -m ada_llm.auth create-key --tenant series-demo --name claude-code)
claude mcp add --transport http ada http://localhost:8000/mcp \
  --header "Authorization: Bearer $KEY"
```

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

## License

Code: MIT.

Data is not part of this repo. The demo catalogues are built from
[TVmaze](https://www.tvmaze.com) (CC BY-SA 4.0) and the
[CMU Movie Summary Corpus](https://www.cs.cmu.edu/~ark/personas/) (CC BY-SA).
See [docs/DATA.md](docs/DATA.md).
