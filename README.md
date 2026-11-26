# Ada LLM

A data-grounded LLM service built end to end: ingestion, hybrid retrieval,
streaming answers with citations, guardrails, tracing, evals and MCP tools.
Ada-mini, a small open-weight model fine-tuned for the same task and measured
against API models, is planned for Phase 6.

Ada answers questions about a streaming catalogue. Every claim cites the row
it came from, and Ada refuses when the data does not support an answer.

## Status

Phase 0 of 8: foundation. See [docs/STATUS.md](docs/STATUS.md).

| Phase | Scope | State |
|---|---|---|
| 0 | Repo, API skeleton, database, CI | done |
| 1 | CSV and Sheets ingestion, validation, PII | next |
| 2 | Hybrid retrieval, rerank, retrieval evals | planned |
| 3 | Streaming chat API, guardrails, budgets | planned |
| 4 | Tracing, metrics, eval gate in CI | planned |
| 5 | MCP server and agent loop | planned |
| 6 | Ada-mini: QLoRA fine-tune, quantize, serve | planned |
| 7 | TypeScript BFF, multi-tenancy, audit | planned |
| 8 | Kubernetes, write-up, public release | planned |

## Quick start

Needs Docker, git and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Hercegman/ada-llm.git
cd ada-llm
scripts/bootstrap.sh
make dev
curl -s localhost:8000/readyz
```

`scripts/bootstrap.sh` creates `.env`, installs dependencies, starts
Postgres with pgvector and runs the tests.

## Docs

- [Plan](docs/PLAN.md): product, architecture, decisions, phases
- [Research](docs/RESEARCH.md): findings and sources
- [Status](docs/STATUS.md): current state and log
- [Agent instructions](CLAUDE.md): rules for Claude Code and opencode

## Stack

Python 3.13, FastAPI, Postgres 18 + pgvector, Docker Compose, uv, ruff,
pytest, GitHub Actions. Planned: LiteLLM, llama.cpp, Langfuse,
OpenTelemetry, DeepEval, promptfoo, MCP, NestJS, Kubernetes.

## License

MIT
