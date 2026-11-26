"""Retrieval metrics. `ranked` is the result list, best first. `expected` is the gold answer.

recall@k  share of the expected titles that appear in the top k. "Did we find it?"
MRR       1 / rank of the first correct title, 0 when none. "How high is it?"
nDCG@k    like recall, but a correct title counts more the higher it is ranked,
          scaled so that a perfect ranking scores 1.
"""

import math
from collections.abc import Collection, Sequence


def recall_at_k(ranked: Sequence[str], expected: Collection[str], k: int) -> float:
    if not expected:
        return 0.0
    return len(set(ranked[:k]) & set(expected)) / len(set(expected))


def reciprocal_rank(ranked: Sequence[str], expected: Collection[str]) -> float:
    for rank, key in enumerate(ranked, start=1):
        if key in expected:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(ranked: Sequence[str], expected: Collection[str], k: int) -> float:
    if not expected:
        return 0.0
    gain = sum(
        1.0 / math.log2(rank + 1) for rank, key in enumerate(ranked[:k], start=1) if key in expected
    )
    ideal = sum(1.0 / math.log2(rank + 1) for rank in range(1, min(len(set(expected)), k) + 1))
    return gain / ideal


def percentile(values: Sequence[float], share: float) -> float:
    """Nearest-rank percentile, share in 0..1."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(share * len(ordered)) - 1))]
