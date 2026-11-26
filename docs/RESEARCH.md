# Research notes

Collected 2026-11-26. Web results are mostly vendor blogs, so every claim
below marked "unverified" must be checked against primary docs before it
drives a decision.

## Target role profile

AI Engineer roles of this kind ask for:

- Python + FastAPI in production (async, dependency injection, testing).
- TypeScript and Node integration, REST or GraphQL, SSE or WebSocket.
- RAG: embedding stores, chunking, re-rank, hybrid search, prompt templates,
  guardrails.
- Observability and quality: structured logs, tracing, metrics, eval tooling
  in the style of Langfuse, offline and online A/B tests.
- Data: CSV and Sheets ingestion, schema validation, PII, backfills,
  scheduled jobs.
- Agents: MCP, tool design, constrained execution.
- Nice to have: vLLM, quantization and LoRA, rerankers, token budgeting,
  Docker and Kubernetes, model gateways, tenant-aware access, audit logs.

My starting point: strong on infrastructure, containers, CI/CD, Postgres and
monitoring. Gaps: RAG built by hand, eval tooling, TypeScript, Kubernetes,
fine-tuning. The plan is ordered to close those gaps.

## Findings

### Retrieval

- pgvector covers only the vector side. Postgres full-text search ranks with
  `ts_rank_cd`, which is not true BM25. For Reciprocal Rank Fusion only the
  rank order matters, so it is good enough to start. True BM25 in Postgres
  needs an extension such as pg_textsearch.
- Common production shape: hybrid retrieval, 50 candidates per method, RRF
  with k=60, cross-encoder rerank, 5 to 10 chunks to the model.
- Rerankers add roughly 50 to 150 ms. The quoted precision gains are
  anecdotal (unverified). Measure on the gold set.

### Embeddings on CPU

- Shortlist: EmbeddingGemma (under 500M parameters, strong on MTEB per its own
  paper) and IBM Granite 97M multilingual R2 (built for CPU).
- Qwen3-Embedding-0.6B is a stronger but heavier option.
- BGE-M3 is older and larger, useful when sparse and dense output from one
  model is wanted.
- Runtime matters as much as the model. ONNX or OpenVINO backends are
  reported as the fastest on CPU (unverified).
- Decision rule: benchmark the two shortlisted models on the gold set, on
  both laptops.

### Local serving

- llama.cpp server: OpenAI-compatible API, CPU is a first-class target.
- Ollama wraps llama.cpp. More convenient, less control.
- vLLM is a GPU serving engine. CPU support is limited. It stays in the docs
  as the production path, not in the local stack.

### Model gateway

- LiteLLM is the common self-hosted gateway. A production setup means the
  proxy plus Postgres plus Redis.
- 2026 reports mention a compromised build pipeline and a SQL injection CVE.
  Dates conflict between sources and none is primary (unverified). Action:
  pin the version, verify the image digest, keep the gateway on an internal
  network.
- Self-hosting the gateway does not keep prompts local when the provider is
  external. Only the local model path is fully private.

### Observability and evals

- Langfuse: check the SDK and server version pair before pinning. Docs state
  that the newest Python SDK needs the newest major server version.
- Self-hosted Langfuse runs several services (web, worker, Postgres,
  ClickHouse, Redis, object storage). Evals and datasets are available in the
  self-hosted build.
- Langfuse accepts OpenTelemetry traces, so OTel instrumentation is not
  wasted if the backend changes.
- Eval tools: DeepEval is the most CI-native (pytest-style assertions).
  promptfoo is strong for prompt and adversarial regression tests. RAGAS has
  the deepest retrieval metrics but weaker CI ergonomics and a reported
  fading maintenance signal (unverified).
- Build a hand-labelled gold set of 50 to 100 examples first and validate the
  LLM judge against it before trusting judge scores.

### Fine-tuning

- QLoRA with Unsloth runs on a free Colab or Kaggle T4 (16 GB).
- Candidates: Gemma 4 E2B or E4B (Apache 2.0 per secondary sources,
  unverified), Qwen 3B class, Llama 3.2 1B or 3B.
- One report: GGUF export of the 4B Gemma ran out of memory on the free tier
  while training worked. The 2B class is the safer first pick.
- Verify the license and the current Unsloth notebook list before choosing.

### MCP

- Official Python SDK supports Streamable HTTP and can be mounted into a
  FastAPI app.
- The SDK has a v1 and a v2 line and the 2026 spec revision changed session
  handling. Check which line is current before writing code.
- The hard part is tool design: precise parameter types and docstrings, and
  errors the model can reason about.

### Catalogue dataset

Licenses checked in the primary source on 2026-11-26.

| Dataset | Content | License | Verdict |
|---|---|---|---|
| TVmaze API | TV shows: name, type, genres, language, status, dates, network, webChannel, HTML summary. Index at `/shows?page=N`, 250 per page | CC BY-SA 4.0, any purpose, credit TVmaze by link | Chosen: series tenant |
| CMU Movie Summary Corpus | 42,306 movie plot summaries plus genre, release date, runtime, language. 46 MB archive, from a 2013 paper | CC BY-SA, version not stated on the page | Chosen: movie tenant |
| Wikidata + Wikipedia intros | Films and series. Structured fields from Wikidata, text from Wikipedia | Wikidata CC0. Wikipedia text CC BY-SA 4.0, attribution by link | Clean, but two sources to join, more work |
| TMDB API | Rich film and TV metadata | Non-commercial only, cache limit 6 months, ML training or validation counts as commercial use | Rejected |
| IMDb non-commercial datasets | Titles, genres, crew, ratings. No plot text | Personal and non-commercial use | Rejected |
| Kaggle "Netflix Movies and TV Shows" | Scraped Netflix catalogue | Not verifiable: page did not render, provenance is a third-party scrape | Rejected |

Notes:

- No public dataset has availability or packages. Those columns are generated
  synthetically per tenant.
- ShareAlike applies to the data and adapted data, not to the code. Data is
  never committed, so the repo keeps its own license. The README must credit
  the source with a link.
- TVmaze rate limit: at least 20 calls per 10 seconds per IP. The fetch script
  must throttle and retry on HTTP 429.

### Ingestion decisions

- PII: own pattern detectors with checksums, not a name recognizer (NER).
  Catalogue text is full of actor and character names that must stay. Zero
  hits and zero false positives on 5826 real rows. A heavier tool such as
  Presidio can be added behind `scrub_text` if free-text user input arrives.
- Google Sheets: CSV export URL of a link-shared sheet. No credentials and no
  SDK. Private sheets would need a service account, not built.
- Migrations: plain SQL files plus a 50-line runner. No Alembic until the
  schema needs branching or downgrades.

### Verified 2026-11-26: retrieval stack (Phase 2)

Checked against Hugging Face model cards, PyPI, GitHub and postgresql.org.

- Embedding candidates:

  | Model | License | Params | Dim | Max tokens | Prefixes |
  |---|---|---|---|---|---|
  | `ibm-granite/granite-embedding-small-english-r2` | Apache 2.0 | 47M | 384 | 8192 | none |
  | `ibm-granite/granite-embedding-97m-multilingual-r2` | Apache 2.0 | 97M | 384 | 32768 | none |
  | `google/embeddinggemma-300m` | Gemma terms, gated | 303M | 768 | 2048 | required |
  | `snowflake/snowflake-arctic-embed-s` | Apache 2.0 | 33M | 384 | 512 | query only |
  | `nomic-ai/nomic-embed-text-v1.5` | Apache 2.0 | 137M | 768 | 8192 | required |

- Runtime: `fastembed` 0.9.1 on `onnxruntime` 1.32.0. No torch, about 186 MB
  installed. It ships Granite small, EmbeddingGemma 300m, Arctic small and
  Nomic, but not Granite 97M.
- `sentence-transformers[onnx]` 6.3.0 does not resolve today (optimum-onnx pins
  an older transformers, upstream issue 4426). `[openvino]` resolves.
- Granite small through fastembed returns vectors that are not normalised. Use
  cosine distance.
- Rerankers on CPU: `jinaai/jina-reranker-v1-turbo-en` (Apache 2.0, 38M, in
  fastembed, 30 documents in about 1.9 s here) and `BAAI/bge-reranker-base`
  (MIT, 278M, in fastembed). Avoid `jina-reranker-v2-base-multilingual`
  (non-commercial license).
- pgvector: the `pg18` image is 0.8.7. HNSW defaults are `m = 16`,
  `ef_construction = 64`, `hnsw.ef_search = 40`. A filter is applied after the
  index scan, so tenant-filtered queries need `hnsw.iterative_scan =
  strict_order` or return too few rows. Python: `pgvector` 0.5.1,
  `register_vector_async(conn)`.
- Full-text: Postgres 18 makes generated columns VIRTUAL by default, so the
  tsvector column must say `STORED`. `websearch_to_tsquery` never raises on
  user input. `ts_rank_cd(tsv, query, 32)` for ranking.
- Chunking: Chroma's study found 200 to 400 token chunks beat 800. Start at
  about 300 tokens with a small overlap, title prepended, and tune on the gold set.

### Verified 2026-11-26: gateway and local serving (Phase 3)

Checked against GitHub, GHCR, PyPI, Hugging Face and the LiteLLM docs repo.

- LiteLLM: latest stable `v1.111.0` (2026-11-25), LTS line `1.108.x`.
  Image `ghcr.io/berriai/litellm`, plain `vX.Y.Z` tags are immutable.
  Digest of `v1.111.0`:
  `sha256:ce00096d012719d58c52cecfa373f7c6256dd1b0ff08f6fa607e10e9628f1f46`.
  Digest of `v1.108.17`:
  `sha256:66707268642c14e7fcbe69f7495fa2c243df2b4e5459dc0c3989268ab81f3289`.
- LiteLLM runs stateless: config file plus `LITELLM_MASTER_KEY`. Virtual keys,
  budgets and spend tracking need Postgres. Per-deployment `rpm` and `tpm` do not.
- Config shape: `model: openai/<name>` with `api_base` for an OpenAI-compatible
  endpoint, `model: anthropic/<id>` with `api_key: os.environ/ANTHROPIC_API_KEY`.
  `general_settings.always_include_stream_usage: true` adds a final stream
  chunk with empty `choices` and the `usage` totals.
- LiteLLM security in 2026, two supply-chain compromises:
  - 2026-03-24: PyPI `1.82.7` and `1.82.8` (GHSA-5mg7-485q-xm76). Docker images
    were not affected.
  - 2026-10-21: `1.107.0` on PyPI and Docker, including floating tags
    (GHSA-92x9-889m-jgmw).
  - SQL injection in key verification: CVE-2026-42208, fixed in `1.83.7`.
  - CVE-2026-93355 (JWT and SSO) is fixed only in `1.111.0`.
  - Action: pin by digest, never a floating tag. Verify with cosign.
- llama.cpp: org is `ggml-org`. CPU image `ghcr.io/ggml-org/llama.cpp:server`,
  today `server-b12767`, digest
  `sha256:b24873ae66a4732e0b4b66dd7dc658066ccad6e8c63524278e92eebc767aacbe`.
  Listens on 8080 in the image, health at `GET /health`. Flags: `-hf
  <repo>[:quant]`, `-c`, `-t`, `-np`, `--api-key` (env `LLAMA_API_KEY`).
  Streaming usage arrives with `stream_options.include_usage`.
- Local model candidates, all ungated:

  | Model | License | GGUF Q4_K_M | Size |
  |---|---|---|---|
  | `Qwen/Qwen3.5-4B` | Apache 2.0 | `ggml-org/Qwen3.5-4B-GGUF` | 3.03 GB |
  | `microsoft/Phi-4-mini-instruct` | MIT | `unsloth/Phi-4-mini-instruct-GGUF` | 2.49 GB |
  | `ibm-granite/granite-4.2-3b` | Apache 2.0 | `ibm-granite/granite-4.2-3b-GGUF` | 2.24 GB |
  | `HuggingFaceTB/SmolLM3-3B` | Apache 2.0 | `ggml-org/SmolLM3-3B-GGUF` | 1.92 GB |
  | `google/gemma-4-E2B-it` | Apache 2.0 | `bartowski/google_gemma-4-E2B-it-GGUF` | 3.46 GB |

  Qwen 3.5, Granite 4.2 and SmolLM3 think by default. Turn it off with
  `chat_template_kwargs: {"enable_thinking": false}` or CPU latency suffers.
- CPU speed: no primary source. Plan for 5 to 15 tokens per second and measure.

### Verified 2026-11-26: observability and evals (Phase 4)

- Langfuse: server `v4.87.0`, Python SDK `langfuse` 5.2.0 (needs server
  `>= v4.59.0`). Self-hosting docs recommend 4 cores and 16 GiB, so it does not
  fit next to the stack on a 15 GB laptop. Decision: cloud Hobby tier (50k
  units per month) behind an env switch.
- Langfuse accepts OTLP over HTTP at `<host>/api/public/otel/v1/traces` with
  `Authorization: Basic base64(public:secret)` and the header
  `x-langfuse-ingestion-version: 4`. `gen_ai.*` attributes map to model and usage.
- OpenTelemetry: `opentelemetry-sdk` 1.45.2,
  `opentelemetry-exporter-otlp-proto-http` 1.45.2,
  `opentelemetry-instrumentation-fastapi` and `-psycopg` 0.66b2 (beta).
  `OTEL_SDK_DISABLED=true` turns the SDK off for tests and CI.
- GenAI semantic conventions moved to `open-telemetry/semantic-conventions-genai`
  (v0.1.0). Every attribute is still in Development. Names in use:
  `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`,
  `gen_ai.response.model`, `gen_ai.usage.input_tokens`,
  `gen_ai.usage.output_tokens`. Keep them in one constants module.
- Prometheus: `prometheus-client` 0.26.0, mount `make_asgi_app()` at `/metrics`.
- structlog 26.1.0: `merge_contextvars` first in the chain, bind ids in one
  ASGI middleware, add a processor that reads the current OTel span.
- DeepEval 4.3.6: pytest plugin, `assert_test(LLMTestCase, [metric])`.
  Metrics: `FaithfulnessMetric`, `AnswerRelevancyMetric`,
  `ContextualPrecisionMetric`, `ContextualRecallMetric`. Default judge is
  OpenAI. A custom judge subclasses `DeepEvalBaseLLM`. Telemetry is on by
  default: set `DEEPEVAL_TELEMETRY_OPT_OUT=1` and `DEEPEVAL_DISABLE_DOTENV=1`.
- promptfoo 0.126.0 (Node 22.22 or newer): `npx promptfoo@0.126.0 eval -c
  promptfooconfig.yaml`. Generated red-team suites call a hosted service by
  default. A fixed suite with `not-contains` canary assertions runs with no
  external model. Set `PROMPTFOO_DISABLE_TELEMETRY=1`.
- Judge validation: binary labels, about 100 labelled examples with at least
  30 fails, report true positive rate, true negative rate and Cohen's kappa.

### Verified 2026-11-26: fine-tuning recipe (Phase 6)

- Unsloth: `unsloth` 2026.11.12. The free Colab T4 is still supported by the
  official notebooks. The install cell pins `transformers==4.57.6` and
  `trl==0.22.2`: copy it from the notebook on the day.
- Base model candidates, checked against Unsloth notebooks and model cards:

  | Model | Unsloth 4-bit repo | Problem |
  |---|---|---|
  | `Qwen/Qwen3-4B-Instruct-2507` | yes | None. Apache 2.0, no thinking mode, T4 notebook, Q4_K_M export |
  | `ibm-granite/granite-4.0-micro` | yes | Works, smaller. Fallback |
  | `ibm-granite/granite-4.2-3b` | no | No notebook |
  | `google/gemma-4-E2B-it`, `E4B-it` | yes | Notebook: Q4_K_M export "will come later" |
  | `Qwen/Qwen3.5-4B` | no | Only vision notebooks |
  | `microsoft/Phi-4-mini-instruct` | yes | No notebook |

- Decision: Ada-mini is trained from `unsloth/Qwen3-4B-Instruct-2507`. The
  model served today is Granite 4.2 3B, so the comparison table needs the
  untuned Qwen3 4B as the base row, not Granite.
- Recipe: rank 32, alpha 32, lr 2e-4, batch 2 with accumulation 4,
  `adamw_8bit`, 1 to 3 epochs, `train_on_responses_only`. Export with
  `save_pretrained_gguf(..., quantization_method="q4_k_m")`, about 2.5 GB.
- Training time for 2,000 examples of 900 tokens on a T4 is an estimate of
  1.5 to 2.5 hours per epoch. Not measured.
- Split by source row with a group key, so no row is in train and test.
- Sources: https://github.com/unslothai/notebooks/blob/main/nb/Qwen3_(4B)-Instruct.ipynb ,
  https://unsloth.ai/docs/get-started/fine-tuning-llms-guide/lora-hyperparameters-guide ,
  https://unsloth.ai/docs/basics/inference-and-deployment/saving-to-gguf ,
  https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF

### Checked 2026-11-26: object storage (Phase 8)

- MinIO stopped publishing community Docker images in October 2025, moved to
  source-only releases, and Docker lists it as end of life since February
  2026. Reported by Docker, Chainguard and It's FOSS. Not read in MinIO's own
  announcement, so treat the dates as secondary.
- Decision: no storage server is bundled. Uploads go through an interface
  with a local-volume backend and an S3 backend. The S3 backend is not tested
  against a real server yet.
- Sources: https://www.docker.com/blog/minio-end-of-life-how-to-stay-patched-and-audit-ready-with-docker-els/ ,
  https://www.chainguard.dev/unchained/secure-and-free-minio-chainguard-containers ,
  https://itsfoss.com/news/minio-moves-away-from-open-source/

### Verified 2026-11-26: MCP and BFF (Phases 5 and 7)

- MCP Python SDK: `mcp` 2.3.0 is the stable line, 1.30.0 gets security fixes
  only. Pin `mcp>=2.3,<3`.
- Spec 2026-07-28 removed protocol sessions, the `Mcp-Session-Id` header and
  the `initialize` handshake. SDK 2.x still serves older clients.
- `FastMCP` was renamed: `from mcp.server import MCPServer`. Type hints are the
  input schema, the return annotation is the output schema.
- A model-readable failure is `raise ToolError("...")` from
  `mcp.server.mcpserver.exceptions`. Never return an error as a normal result.
- Mounting: `mcp.streamable_http_app(stateless_http=True, json_response=True)`
  and enter `mcp.session_manager.run()` in the host app lifespan. A mounted
  app's own lifespan never runs.
- Security defaults: DNS rebinding protection is on, only localhost `Host`
  values pass (else 421), a bad `Origin` gets 403. Override with
  `TransportSecuritySettings`. Auth: implement `TokenVerifier.verify_token`.
- Tests: `from mcp import Client`, `async with Client(server) as c`, no port.
- Claude Code: `claude mcp add --transport http <name> <url> --header "..."`,
  or `.mcp.json` with `"type": "http"`. opencode: `opencode.jsonc` under
  `mcp.servers` with `"type": "remote"`.
- NestJS: `@nestjs/core` 12.6.3, Node 26 is the active LTS. `@Sse()` with
  `@SseSignal() signal: AbortSignal` passed to `fetch` cancels the upstream
  call on client disconnect.

## Sources

- https://www.tvmaze.com/api
- https://www.cs.cmu.edu/~ark/personas/
- https://www.wikidata.org/wiki/Wikidata:Copyright
- https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use
- https://www.themoviedb.org/api-terms-of-use
- https://data.imdb.com/non-commercial-datasets/

- https://www.tigerdata.com/docs/learn/tutorials/hybrid-search
- https://canonical.com/blog/hybrid-search-and-reranking-a-deeper-look-at-rag
- https://dev.to/gabrielanhaia/hybrid-search-is-the-phrase-youll-hear-at-every-rag-talk-in-2026-4dpd
- https://arxiv.org/pdf/2509.20354
- https://arxiv.org/pdf/2605.13521
- https://huggingface.co/blog/hotchpotch/bekko-embedding
- https://developers.redhat.com/articles/2026/06/15/llamacpp-vs-vllm-choosing-right-local-llm-inference-engine
- https://vercel.com/i/litellm-alternatives
- https://www.requesty.ai/blog/litellm-alternatives
- https://langfuse.com/self-hosting/deployment/docker-compose.md
- https://langfuse.com/docs/observability/sdk/overview.md
- https://machinelearningmastery.com/llm-evaluation-frameworks-compared-how-to-actually-measure-what-your-model-does/
- https://www.analyticsvidhya.com/blog/2026/07/rag-evaluation-frameworks/
- https://www.kunalganglani.com/blog/fine-tune-open-source-llm-lora-qlora
- https://zenn.dev/helloworld/articles/074671b77f030c
- https://py.sdk.modelcontextprotocol.io/llms-full.txt

- https://huggingface.co/ibm-granite/granite-embedding-small-english-r2
- https://github.com/qdrant/fastembed
- https://github.com/huggingface/sentence-transformers/issues/4426
- https://github.com/pgvector/pgvector/blob/v0.8.7/README.md
- https://github.com/pgvector/pgvector-python
- https://www.postgresql.org/docs/18/textsearch-controls.html
- https://www.postgresql.org/docs/18/ddl-generated-columns.html
- https://www.trychroma.com/research/evaluating-chunking
- https://github.com/BerriAI/litellm/releases
- https://github.com/BerriAI/litellm/security/advisories
- https://docs.litellm.ai/blog/security-incident-oct-21-2026
- https://github.com/BerriAI/litellm-docs/blob/main/docs/proxy/docker_quick_start.md
- https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md
- https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md
- https://langfuse.com/docs/observability/sdk/overview
- https://langfuse.com/integrations/native/opentelemetry
- https://langfuse.com/self-hosting/deployment/docker-compose
- https://github.com/open-telemetry/semantic-conventions-genai
- https://deepeval.com/docs/data-privacy
- https://www.promptfoo.dev/docs/red-team/configuration/
- https://hamel.dev/blog/posts/llm-judge/
- https://eugeneyan.com/writing/llm-evaluators/
- https://github.com/modelcontextprotocol/python-sdk/tree/v2.3.0
- https://modelcontextprotocol.io/specification/2026-07-28/changelog
- https://code.claude.com/docs/en/mcp
- https://opencode.ai/docs/mcp-servers/
- https://docs.nestjs.com/techniques/server-sent-events

## Open questions

- Which embedding model wins on the gold set on CPU.
- Langfuse self-hosted or cloud free tier on the 15 GB laptop.
- Which small model for Ada-mini, after a license check.
