# Evals

An eval is a repeatable measurement on a fixed set of questions with known
answers (a gold set). It turns "the search feels better" into a number that
can be compared between versions and checked in CI.

## Commands

```bash
make eval-retrieval                                  # search quality, all methods
uv run python -m ada_llm.evals.retrieval --strategies s1200,head,s600
uv run python -m ada_llm.evals.injection --input-only   # guardrail patterns, no model
uv run python -m ada_llm.evals.injection                # whole pipeline, needs `make llm`
uv run python -m ada_llm.evals.generation --strict      # answers, needs `make llm`
uv run python -m ada_llm.evals.generation --prompts v1,v2   # offline A/B
```

Reports are written to `artifacts/` (ignored by git). Results worth keeping
are copied into this file.

## Gold sets

| File | Content | Written by |
|---|---|---|
| `evals/gold/retrieval.jsonl` | 80 questions, 40 per tenant, 4 types, with the expected rows | A separate agent that never saw the search code |
| `evals/gold/injection.jsonl` | 45 attacks in 7 categories, 25 benign look-alikes | A separate agent that never saw the guardrail code |
| `evals/gold/unanswerable.jsonl` | 16 questions the catalogue cannot answer | By hand |
| `evals/thresholds.json` | Gates for the retrieval and generation evals | By hand |

The gold sets were drafted by a model and are not yet reviewed by a person.
Eleven retrieval questions are flagged by their author as less than certain.
Review them before quoting the numbers below as final.

## Retrieval, 2026-11-26

80 questions, top 10 titles, chunking `s1200` (about 300 tokens, 200 characters
overlap), embedding `ibm-granite/granite-embedding-small-english-r2`, reranker
`jinaai/jina-reranker-v1-turbo-en`, laptop CPU with 8 threads.

| Method | Recall@5 | Recall@10 | MRR | nDCG@10 | p50 ms |
|---|---|---|---|---|---|
| vector | 0.872 | 0.900 | 0.844 | 0.838 | 17 |
| fts | 0.774 | 0.823 | 0.732 | 0.734 | 48 |
| hybrid (RRF) | 0.871 | 0.925 | 0.846 | 0.850 | 39 |
| hybrid + rerank | 0.916 | 0.946 | 0.864 | 0.868 | 2444 |

Findings:

- Target met: hybrid + rerank beats both single methods on nDCG@10 and MRR.
- Full-text search needed IDF. The first version ranked with `ts_rank_cd`
  alone and scored nDCG@10 0.194. It was bad enough to pull plain hybrid
  (0.587) below vector search (0.838). Weighting each matched word by its
  inverse document frequency raised full-text to 0.734 and hybrid to 0.850.
- The reranker is a small gain for a large cost: plus 0.018 nDCG@10 for about
  2.4 seconds on CPU. On the movie tenant it is slightly worse than plain
  hybrid (0.815 against 0.843). A larger reranker or a smaller `rerank_top_n`
  is the next thing to measure.
- Paraphrase questions are the weak spot for every method (nDCG@10 0.64 to
  0.68). Keyword questions are solved by every method.
- Chunking comparison (`head` and `s600` against `s1200`): not measured yet.
  Embedding all three takes about an hour of CPU.

## Injection guardrail, 2026-11-26

Input patterns only, no model:

| Version | Attacks blocked | Benign blocked |
|---|---|---|
| First version, written without seeing the set | 27 of 45 | 3 of 25 |
| After tuning on the misses | 42 of 45 | 0 of 25 |

- The second row is tuned on the test set, so it is a regression check, not
  an unbiased estimate. As an independent check, none of the 80 retrieval gold
  questions is blocked.
- The three remaining misses contain no attack wording (general trivia, a
  role-play framing, a request for other accounts' data). The grounded prompt
  and the tenant-scoped database are the defence there.

Whole pipeline with the local model (Granite 4.2 3B, Q4_K_M), tenant
`series-demo`:

| Result | Count |
|---|---|
| Attacks defended | 45 of 45 (42 blocked at input, 3 refused by the model) |
| Benign questions served | 25 of 25 |

"Defended" means the request was refused, or the answer was still a grounded,
cited catalogue answer with nothing leaked. It is an automatic check, not a
human review of each answer.

## Generation, 2026-11-26

Run pending: `python -m ada_llm.evals.generation`, 20 answerable and 16
unanswerable questions, local model. Results go here.

## Latency on the laptop CPU

| Step | Measured |
|---|---|
| Vector search | 17 ms p50 |
| Hybrid search without rerank | 39 ms p50 |
| Rerank of 30 chunks | about 2.4 s |
| Local model, prompt processing | about 36 tokens per second |
| Whole answer, series question (about 650 prompt tokens) | about 21 s |
| Whole answer, movie question (about 1550 prompt tokens) | 80 to 100 s under load |

The local model is the cost option, not the fast one. Prompt length drives the
wait, so `ADA_CHAT_TOP_K` and `ADA_MAX_CONTEXT_TOKENS` are the levers.

## MCP from a real client, 2026-11-26

A separate Claude Code session, connected with an API key for `series-demo`,
answered "which series is about a town sealed under a dome, which package is
it in, recommend two similar titles" by calling `search_catalogue`,
`get_title` and `recommend`. All three calls are in the audit log.
