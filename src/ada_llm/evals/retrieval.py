"""Retrieval report: every search method on the gold set, one command.

Usage: python -m ada_llm.evals.retrieval    (or: make eval-retrieval)
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import psycopg
from pydantic import BaseModel, Field

from ada_llm.config import Settings, get_settings
from ada_llm.evals.metrics import ndcg_at_k, percentile, recall_at_k, reciprocal_rank
from ada_llm.ingest.store import find_tenant
from ada_llm.retrieval.models import Embedder, Reranker
from ada_llm.retrieval.runtime import make_embedder, make_reranker, search_config
from ada_llm.retrieval.search import Mode, search

TOP_K = 10
# (label, search mode, use the reranker)
METHODS: tuple[tuple[str, Mode, bool], ...] = (
    ("vector", "vector", False),
    ("fts", "fts", False),
    ("hybrid", "hybrid", False),
    ("hybrid + rerank", "hybrid", True),
)


class GoldQuestion(BaseModel):
    id: str
    tenant: str
    type: Literal["paraphrase", "keyword", "attribute", "multi"]
    question: str = Field(min_length=1)
    expected: list[str] = Field(min_length=1)
    note: str = ""


@dataclass
class Score:
    strategy: str
    method: str
    group: str  # "all", a tenant slug or a question type
    questions: int
    recall_at_5: float
    recall_at_10: float
    mrr: float
    ndcg_at_10: float
    p50_ms: float
    p95_ms: float


def load_gold(path: Path) -> list[GoldQuestion]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [GoldQuestion.model_validate_json(line) for line in lines if line.strip()]


def summarise(strategy: str, method: str, group: str, results: list[dict]) -> Score:
    def mean(key: str) -> float:
        return statistics.fmean(result[key] for result in results)

    latencies = [result["ms"] for result in results]
    return Score(
        strategy,
        method,
        group,
        len(results),
        mean("recall_at_5"),
        mean("recall_at_10"),
        mean("mrr"),
        mean("ndcg_at_10"),
        percentile(latencies, 0.5),
        percentile(latencies, 0.95),
    )


async def evaluate(
    conn: psycopg.AsyncConnection,
    gold: list[GoldQuestion],
    strategies: list[str],
    settings: Settings,
    embedder: Embedder,
    reranker: Reranker,
) -> tuple[list[Score], list[dict]]:
    tenant_ids: dict[str, int] = {}
    for slug in sorted({question.tenant for question in gold}):
        tenant_id = await find_tenant(conn, slug)
        if tenant_id is None:
            raise ValueError(f"Gold set tenant {slug!r} is not loaded.")
        tenant_ids[slug] = tenant_id
    await conn.commit()

    scores: list[Score] = []
    details: list[dict] = []
    for strategy in strategies:
        config = search_config(settings, strategy)
        for label, mode, use_reranker in METHODS:
            results: list[dict] = []
            for question in gold:
                started = time.perf_counter()
                hits = await search(
                    conn,
                    tenant_ids[question.tenant],
                    question.question,
                    embedder=embedder,
                    config=config,
                    mode=mode,
                    reranker=reranker if use_reranker else None,
                    top_k=TOP_K,
                )
                ranked = [hit.source_id for hit in hits]
                results.append(
                    {
                        "id": question.id,
                        "tenant": question.tenant,
                        "type": question.type,
                        "strategy": strategy,
                        "method": label,
                        "ranked": ranked,
                        "expected": question.expected,
                        "recall_at_5": recall_at_k(ranked, question.expected, 5),
                        "recall_at_10": recall_at_k(ranked, question.expected, 10),
                        "mrr": reciprocal_rank(ranked, question.expected),
                        "ndcg_at_10": ndcg_at_k(ranked, question.expected, 10),
                        "ms": (time.perf_counter() - started) * 1000,
                    }
                )
            details += results
            scores.append(summarise(strategy, label, "all", results))
            groups: dict[str, list[dict]] = defaultdict(list)
            for result in results:
                groups[result["tenant"]].append(result)
                groups[result["type"]].append(result)
            scores += [
                summarise(strategy, label, group, members)
                for group, members in sorted(groups.items())
            ]
            print(f"  done: {strategy}, {label}", flush=True)
    return scores, details


def _table(scores: list[Score], first_column: str) -> list[str]:
    lines = [
        f"| {first_column} | Method | Recall@5 | Recall@10 | MRR | nDCG@10 | p50 ms | p95 ms |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for score in scores:
        first = score.strategy if first_column == "Chunking" else score.group
        lines.append(
            f"| {first} | {score.method} | {score.recall_at_5:.3f} | {score.recall_at_10:.3f} "
            f"| {score.mrr:.3f} | {score.ndcg_at_10:.3f} "
            f"| {score.p50_ms:.0f} | {score.p95_ms:.0f} |"
        )
    return lines


def verdict(scores: list[Score], strategy: str) -> tuple[bool, str]:
    """The Phase 2 target: hybrid + rerank beats both single methods."""
    overall = {s.method: s for s in scores if s.strategy == strategy and s.group == "all"}
    best = overall["hybrid + rerank"]
    wins = all(
        best.ndcg_at_10 > overall[single].ndcg_at_10 and best.mrr > overall[single].mrr
        for single in ("vector", "fts")
    )
    state = "beats" if wins else "does NOT beat"
    return wins, (
        f"On `{strategy}`, hybrid + rerank {state} both single methods on nDCG@10 and MRR "
        f"(nDCG@10 {best.ndcg_at_10:.3f} against vector {overall['vector'].ndcg_at_10:.3f} "
        f"and fts {overall['fts'].ndcg_at_10:.3f})."
    )


def render(
    scores: list[Score], *, gold_count: int, embedder: str, reranker: str, main_strategy: str
) -> str:
    overall = [score for score in scores if score.group == "all"]
    breakdown = [s for s in scores if s.strategy == main_strategy and s.group != "all"]
    lines = [
        "# Retrieval report",
        "",
        f"- Gold set: {gold_count} questions. Top {TOP_K} titles per question.",
        f"- Embedding model: `{embedder}`. Reranker: `{reranker}`.",
        f"- {verdict(scores, main_strategy)[1]}",
        "",
        "## All questions",
        "",
        *_table(overall, "Chunking"),
        "",
        f"## Breakdown for `{main_strategy}`",
        "",
        *_table(sorted(breakdown, key=lambda s: (s.group, s.method)), "Group"),
        "",
    ]
    return "\n".join(lines)


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    gold = load_gold(args.gold)
    strategies = [name.strip() for name in args.strategies.split(",") if name.strip()]
    embedder = make_embedder(settings)
    reranker = make_reranker(settings)
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        scores, details = await evaluate(conn, gold, strategies, settings, embedder, reranker)
    main_strategy = args.main or strategies[0]
    report = render(
        scores,
        gold_count=len(gold),
        embedder=embedder.model,
        reranker=reranker.model,
        main_strategy=main_strategy,
    )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "retrieval_report.md").write_text(report, encoding="utf-8")
    (args.out / "retrieval_report.json").write_text(
        json.dumps({"scores": [asdict(s) for s in scores], "details": details}, indent=1),
        encoding="utf-8",
    )
    print(report)
    print(f"Written to {args.out}/retrieval_report.md and .json")
    if not args.strict:
        return 0
    # The gate: the main configuration must stay above the agreed floor.
    thresholds = json.loads(args.thresholds.read_text(encoding="utf-8"))
    best = next(
        score
        for score in scores
        if (score.strategy, score.method, score.group) == (main_strategy, "hybrid + rerank", "all")
    )
    failed = [
        f"{label} {value:.3f} is below {thresholds[key]:.2f}"
        for label, key, value in (
            ("recall@10", "retrieval_recall_at_10", best.recall_at_10),
            ("nDCG@10", "retrieval_ndcg_at_10", best.ndcg_at_10),
        )
        if key in thresholds and value < thresholds[key]
    ]
    for problem in failed:
        print(f"GATE FAILED: {problem}", file=sys.stderr)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ada_llm.evals.retrieval", description=__doc__)
    parser.add_argument("--gold", type=Path, default=Path("evals/gold/retrieval.jsonl"))
    parser.add_argument("--strategies", default=get_settings().chunk_strategy)
    parser.add_argument("--main", help="strategy for the verdict and breakdown, default: first")
    parser.add_argument("--out", type=Path, default=Path("artifacts/retrieval"))
    parser.add_argument("--thresholds", type=Path, default=Path("evals/thresholds.json"))
    parser.add_argument("--strict", action="store_true", help="exit 1 below the thresholds")
    try:
        return asyncio.run(_run(parser.parse_args(argv)))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
