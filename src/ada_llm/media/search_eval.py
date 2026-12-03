"""Score scene search against a gold set (evals/gold/scenes.jsonl).

A gold row names the title and the time range where the answer is spoken. A hit
counts when it is from that title and its time range overlaps the gold range.
"""

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GoldQuery:
    id: str
    type: str
    query: str
    source_id: str
    start: float
    end: float


def load_gold(path: str | Path) -> list[GoldQuery]:
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            raw = json.loads(line)
            rows.append(
                GoldQuery(
                    raw["id"],
                    raw["type"],
                    raw["query"],
                    raw["source_id"],
                    float(raw["start"]),
                    float(raw["end"]),
                )
            )
    return rows


def first_relevant(gold: GoldQuery, hits: list[tuple[str, float, float]]) -> int | None:
    """1-based rank of the first hit that answers the query, or None."""
    for rank, (source_id, start, end) in enumerate(hits, 1):
        if source_id == gold.source_id and min(end, gold.end) > max(start, gold.start):
            return rank
    return None


def summarize(ranks: dict[str, tuple[str, int | None]], k: int) -> dict[str, dict[str, float]]:
    """hit@1, hit@k and MRR@k, overall and per query type. `ranks` maps a query
    id to (type, rank)."""
    groups: dict[str, list[int | None]] = defaultdict(list)
    for kind, rank in ranks.values():
        groups["all"].append(rank)
        groups[kind].append(rank)
    out = {}
    for name, values in sorted(groups.items()):
        n = len(values)
        out[name] = {
            "n": n,
            "hit@1": round(sum(r == 1 for r in values) / n, 3),
            f"hit@{k}": round(sum(r is not None and r <= k for r in values) / n, 3),
            f"mrr@{k}": round(sum(1 / r for r in values if r is not None and r <= k) / n, 3),
        }
    return out
