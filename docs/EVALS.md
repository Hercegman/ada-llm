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
uv run python -m ada_llm.media eval                     # ASR WER, subtitle translation chrF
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
## Chunking, 2026-11-27

Same 80 questions, same models. `head` is one chunk per title (the first
1200 characters), `s1200` and `s600` split the whole description.

| Chunking | Chunks | vector | hybrid | hybrid + rerank | Rerank p50 ms |
|---|---|---|---|---|---|
| head | 5826 | 0.815 | 0.837 | 0.875 | 4451 |
| s1200 (default) | 13427 | 0.830 | 0.850 | 0.870 | 2536 |
| s600 | 23880 | 0.838 | 0.836 | 0.886 | 1357 |

Values are nDCG@10.

- The three are close. The largest gap, 0.016, is about one question out of
  80 moving a few places, so it is not a clear win for any of them.
- `s600` is the best with the reranker and the fastest to rerank, because the
  reranker reads shorter passages. It costs 1.8 times the chunks of `s1200`.
- `head` is the cheapest to index and loses little, since most descriptions
  put the premise first.
- The `s1200` numbers moved slightly from the table above (vector 0.838 to
  0.830). The vector index is approximate and now holds three strategies.
- The default stays `s1200` until the gold set is reviewed. See the open
  decision in `docs/STATUS.md`.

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

Local model (Granite 4.2 3B, Q4_K_M), prompt `v1`, 20 answerable gold
questions and 16 unanswerable ones. Deterministic checks, no judge model.

| Measure | Result | Gate |
|---|---|---|
| Answerable questions that got an answer | 5 of 20 (0.25) | 0.70, fails |
| Of those answers, cite an expected row | 5 of 5 (1.00) | 0.70 |
| Of those answers, pass the grounding check | 5 of 5 (1.00), rescored | 0.70 |
| Unanswerable questions refused | 8 of 8 (1.00) | 0.60 |
| Questions that errored | 8 of 36 | run incomplete |
| Time per question | p50 36 s, p95 87 s | |

Read this honestly:

- The small local model fails the gate. It is safe (it never invented an
  answer and never cited a wrong row) but it refuses three out of four
  questions it could have answered. The gold questions are hard on purpose:
  many are descriptions, not questions. Simple questions typed into the UI are
  answered. This gap is the case for a hosted model and for Ada-mini.
- The 8 errors are not the model: the gateway container was restarted by hand
  during the run. Those questions need a rerun.
- The first scoring of this run was wrong. The model often writes the refusal
  sentence and then an explanation, and the check required an exact match, so
  refusals were counted as ungrounded answers. An answer that opens with the
  refusal sentence is now a refusal, and the numbers above use that rule.
- Prompt `v0` is deliberately bad and exists to show the gate failing.

## Prompt A/B, 2026-11-26

Same 36 questions, same local model, prompt `v1` against `v2`. `v2` tells the
model that the user may be describing a title instead of asking a question.
No errors in either run.

| Measure | v1 | v2 |
|---|---|---|
| Answerable questions answered | 5 of 20 | 7 of 20 |
| Answers that cite an expected row | 5 of 5 | 7 of 7 |
| Answers that pass the grounding check | 5 of 5 | 7 of 7 |
| Unanswerable questions refused | 16 of 16 | 16 of 16 |
| Time per question, p50 | 48 s | 49 s |

Verdict: no clear winner, `v1` stays the default.

- `v2` answered two more questions and lost nothing on refusals or citations.
  With 20 questions, two is inside the noise. It is a hint, not a result.
- 13 of the 20 answerable questions were refused under both prompts. The
  wording of the prompt is not the limit. The 3B model is.
- The grounding numbers are rescored with a fixed check, not from a new run.
  The first version marked 1 of 5 (`v1`) and 3 of 7 (`v2`) answers as
  unsupported. All four were correct. Their first sentence only pointed at
  the source ("The description matches source [1], which is ...") and shared
  few words with it. The check now ignores words that talk about the sources
  themselves, still requires a named title to be in the cited source, and
  checks a sentence without a citation against the sources cited just before.
- Neither prompt passes the gate with this model. The next comparison that
  matters is model against model: hosted, and Ada-mini after fine-tuning.
- This run was made while the UI was in use, so the times are upper bounds.

## Speech recognition, 2026-12-03

faster-whisper, int8, beam 5, work laptop CPU (12 threads). WER: lower is
better. Real time factor (RTF): processing time divided by media length.

Model and VAD choice, Tears of Steel (12 min film, 335 reference words from
the official English subtitles):

| Model | VAD | WER | RTF |
|---|---|---|---|
| small | on | 0.403 | 0.03 |
| large-v3-turbo | on | 0.367 | 0.12 |
| small | off | 0.325 | 0.14 |
| large-v3-turbo | off | 0.322 | 0.34 |

VAD dropped 12 of 76 subtitle lines in the action scenes: speech under loud
music looks like no speech. VAD is now off by default (`ADA_ASR_VAD`). On this
film the larger model barely helps, so `small` is a fair choice for English
when speed matters.

Pipeline run, `large-v3-turbo`, VAD off:

| Item | Language | Reference | Ref words | WER | RTF |
|---|---|---|---|---|---|
| Tears of Steel | en | official subtitles | 335 | 0.287 | 0.47 |
| Šuma Striborova (LibriVox) | hr | book text, Wikisource | 2708 | 0.126 | 0.59 |

- The film WER is pessimistic: official subtitles shorten lines, and shouts
  and overlapping dialogue are hard. Two runs with the same settings gave
  0.322 and 0.287: decoding falls back to sampling on hard segments.
- The Croatian WER counts the LibriVox intro and outro as errors, and the
  reader may follow a different edition. Most remaining errors are word
  boundaries and old spellings ("dokle gotu" for "dokle god u").

## Media enrichment with the hosted model, 2026-12-03

Model `api` (claude-haiku-5-5) through the gateway. All four items, every LLM
stage, 52 s wall clock, about 21k input and 9k output tokens (under 0.01 USD).

| Check | Result |
|---|---|
| Subtitle translation en to hr, chrF against the official hr subtitles (Tears of Steel) | 56.6 |
| Chapters | 5, 11, 4 and 4 per item, titles match the content on manual review |
| Summaries | Croatian items summarised in Croatian, correct on manual review |

### Scene search gold set

`evals/gold/scenes.jsonl`: 64 queries with the title and time range of the
answer. A hit counts when its title matches and its time range overlaps.
Types: lexical (words that are spoken), paraphrase, cross (Croatian query,
English film, and the reverse), visual (what is seen). Hand written by reading
the transcripts and captions, so it is small and has the author's bias.

```bash
uv run python -m ada_llm.media eval-search --tenant media-demo --misses
```

| Index | all hit@1 | all hit@5 | MRR@5 | cross hit@5 | visual hit@1 |
|---|---|---|---|---|---|
| speech only, no translation (52 queries) | 0.596 | 0.846 | 0.683 | 0.375 | - |
| speech + translated subtitles (52 queries) | 0.654 | 0.923 | 0.750 | 1.000 | - |
| + captions appended to speech windows (64 queries) | 0.562 | 0.844 | 0.672 | 0.875 | 0.417 |
| + captions as separate shot docs (64 queries) | **0.719** | **0.953** | **0.795** | 0.875 | **0.833** |

- The translation is what makes cross-language search work: cross hit@5 from
  0.375 to 1.0 on the same queries.
- Remaining misses: a name the ASR misspelled (Pahor), an English query on a
  Croatian title (no English text is indexed for Croatian speech), paraphrases
  that share no words with the story text.
- Next: an embedding model with a longer input than 128 tokens, and English
  text for Croatian titles.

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
