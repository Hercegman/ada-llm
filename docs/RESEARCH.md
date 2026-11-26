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

## Sources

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

## Open questions

- Which public catalogue dataset, and under which license.
- Which embedding model wins on the gold set on CPU.
- Langfuse self-hosted or cloud free tier on the 15 GB laptop.
- Which small model for Ada-mini, after a license check.
