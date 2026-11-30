# Ada LLM: agent instructions

Loaded by Claude Code. `AGENTS.md` points here so opencode reads the same file.

## What this is

A portfolio project by Roko Grizelj: a production-style, data-grounded LLM
service (Ada service) plus a fine-tuned small model (Ada-mini). It exists to
prove AI engineering skills for AI Engineer roles.

Roko's background: system engineer on OTT/IPTV platforms. Strong in Linux,
Docker, Postgres, CI/CD and monitoring. Learning: RAG, evals, TypeScript,
Kubernetes, fine-tuning. Explain new AI concepts briefly when they first
appear in the code.

## Start of every session

1. `git pull`
2. Read `docs/STATUS.md`, then the current phase in `docs/PLAN.md`.
3. Work only on the current phase unless asked otherwise.

## End of every session

1. Update `docs/STATUS.md`: what was done, the next step, open decisions.
2. Run `make lint test`.
3. Do not commit or push unless Roko asks in that message. He works on two
   laptops, so remind him to push when the session ends with uncommitted work.

## Rules

- Everything in the repo is in English.
- Never use em dashes or en dashes in any text. Use a hyphen, colon or comma.
- Keep documents lean: short sentences, bullets, tables, commands. No filler.
- No hardcoded operational values in scripts. Use arguments, environment
  variables and prompts.
- Secrets live only in `.env`, which is ignored by git. Keep `.env.example`
  in sync, with placeholders only.
- Never copy data, code, hostnames, IPs or customer names from any employer
  system into this repo. Public or synthetic data only.
- Datasets, model weights and generated artifacts are never committed. Commit
  the script that fetches or builds them.
- The repo is private now and goes public in Phase 8. Write every file and
  commit message as if it were already public.
- Commits use a personal identity, never an employer email. On a new clone,
  check `git config user.email` before the first commit.
- Before writing provider or SDK code, read the current official docs. Model
  ids, prices and SDK versions change fast. Do not rely on memory.
- A feature is done when it has a test and, from Phase 2 on, an eval that
  would catch its regression.
- Report results as they are. A failing test or a worse eval score is stated
  with the output.

## Layout

```
src/ada_llm/        application package
  api/              FastAPI routers
  config.py         settings (env prefix ADA_)
  db.py             database access
  ingest/           catalogue schema, readers, validation, upserts
  datasets/         public dataset fetchers and converters
  migrations/       SQL migrations, applied in order by `make migrate`
  retrieval/        chunking, embeddings, hybrid search, rerank
  chat/             prompts, guardrails, budgets, cache, gateway client
  prompts/          versioned prompt templates (never edit a released version)
  evals/            offline evals: retrieval, injection, generation, eval corpus
  observability/    logs, metrics, tracing, request middleware
  finetune/         training set builder for Ada-mini
  mcp_server.py     MCP tools: search_catalogue, get_title, recommend
  agent.py          bounded agent loop over the MCP tools
  auth.py           API keys, tenant resolution
  storage.py        object storage for uploads (local or S3)
tests/              pytest. Integration tests use the marker `integration`
evals/gold/         gold sets: questions with known answers, committed
gateway/            LiteLLM proxy config
bff/                NestJS backend-for-frontend and chat UI (TypeScript)
k8s/                Kubernetes manifests (kustomize), for kind
db/init/            SQL run on first database start (extensions only)
scripts/            bootstrap and operational scripts
docs/PLAN.md        phases, decisions, requirement map
docs/MEDIA.md       media enrichment architecture (Phase 9)
docs/RESEARCH.md    findings and sources
docs/STATUS.md      current state and session log
docs/DATA.md        fetch commands, catalogue CSV schema, licenses
docs/EVALS.md       eval commands and the latest measured results
docs/K8S.md         running the stack on a kind cluster
compose.yaml        local stack
```

## Commands

```bash
scripts/bootstrap.sh   # first run on a new machine
make up                # start the database
make dev               # run the API with reload on port 8000
make test              # unit tests
make test-int          # integration tests, needs `make up`
make lint              # ruff check and format check
make fmt               # ruff fix and format
make down              # stop the stack
make migrate           # apply SQL migrations
make sync              # start the scheduled sync service
scripts/fetch_dataset.sh {tvmaze|cmu}   # build data/catalogue/*.csv
uv run python -m ada_llm.ingest --help  # load, sync, backfill
uv run python -m ada_llm.retrieval index            # embed rows without current chunks
uv run python -m ada_llm.retrieval search --tenant series-demo "query"
scripts/fetch_model.sh   # download the local chat model (GGUF)
make llm                 # start gateway, local model and cache
make eval-retrieval      # retrieval report on the gold set
uv run python -m ada_llm.evals.injection [--input-only]
uv run python -m ada_llm.evals.generation [--strict] [--prompts v1,v2]
uv run python -m ada_llm.auth create-key --tenant T --name N
uv run python -m ada_llm.agent --tenant T "question"
scripts/demo_setup.sh TENANT:USER ...   # UI logins, writes bff/.env and bff/users.json
make app                 # whole stack in Compose, UI on port 3000
scripts/k8s_up.sh        # whole stack on kind, UI on port 3080
cd bff && npm test && npm run lint && npm run build
```

## Working notes

- Docker on the private laptop: a shell opened before the user joined the
  `docker` group does not see it. Use `newgrp docker` or log in again.
- Embedding on CPU is slow: about 7 chunks per second. Indexing is resumable,
  run it in the background.
- Integration tests use stand-in models (`HashingEmbedder`, `FakeLLM`), so CI
  needs no model download.
- Do not run migrations while indexing runs: the table lock stops the indexer.
- The local model serves one request at a time. An answer takes 20 to 30 s
  on CPU, so evals with the model run in the background.
- Do not run the local model while indexing or a kind cluster runs: both
  use every core and generation drops from about 10 to 0.3 tokens per second.
- llama.cpp keeps a prompt cache of up to 8 GB in memory by default. It is
  turned off with `--cache-ram 0`. Keep that flag when changing the model server.
- Never `pkill -f` with a pattern that also matches your own shell command.

## Related

- `Hercegman/ada`: a separate voice and text assistant that delegates work to
  Claude Code workers. Later it can use Ada LLM through the gateway or MCP.
  Do not merge the two repos.
