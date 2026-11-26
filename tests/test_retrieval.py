import itertools
import math

import pytest

from ada_llm.evals.metrics import ndcg_at_k, percentile, recall_at_k, reciprocal_rank
from ada_llm.evals.retrieval import GoldQuestion, Score, load_gold, verdict
from ada_llm.retrieval.chunking import STRATEGIES, Strategy, chunk_item, header, split_text
from ada_llm.retrieval.models import HashingEmbedder, OverlapReranker
from ada_llm.retrieval.runtime import get_strategy
from ada_llm.retrieval.search import Hit, best_per_item, rrf

SMALL = Strategy("test", max_chars=60, overlap_chars=25)


def test_short_text_is_one_chunk():
    assert split_text("One sentence only.", SMALL) == ["One sentence only."]
    assert split_text("   ", SMALL) == []


def test_chunks_respect_the_limit_and_keep_every_sentence():
    sentences = [f"Sentence number {n} ends here." for n in range(12)]
    chunks = split_text(" ".join(sentences), SMALL)
    assert len(chunks) > 1
    assert all(len(chunk) <= SMALL.max_chars for chunk in chunks)
    joined = " ".join(chunks)
    assert all(sentence in joined for sentence in sentences)


def test_consecutive_chunks_overlap():
    sentences = [f"Fact {n} is true." for n in range(10)]
    chunks = split_text(" ".join(sentences), SMALL)
    for earlier, later in itertools.pairwise(chunks):
        last_sentence = earlier.rsplit(". ", 1)[-1]
        assert later.startswith(last_sentence)


def test_a_sentence_longer_than_the_limit_is_cut_on_words():
    chunks = split_text("word " * 100, SMALL)
    assert all(len(chunk) <= SMALL.max_chars for chunk in chunks)
    assert "".join(chunks).count("word") == 100


def test_head_strategy_keeps_only_the_start():
    assert split_text("x" * 5000, STRATEGIES["head"]) == ["x" * 2000]


def test_every_chunk_carries_the_header():
    assert header("Heat", "movie", ["Crime", "Drama"], 1995) == (
        "Heat (1995), movie. Genres: Crime, Drama."
    )
    assert header("Heat", "movie", [], None) == "Heat, movie."
    chunks = chunk_item(
        title="Heat",
        kind="movie",
        genres=["Crime"],
        release_year=1995,
        description=" ".join(f"Scene {n} happens." for n in range(30)),
        strategy=SMALL,
    )
    assert len(chunks) > 1
    assert all(chunk.startswith("Heat (1995), movie. Genres: Crime.\n") for chunk in chunks)


def test_unknown_strategy_is_a_clear_error():
    with pytest.raises(ValueError, match="Unknown chunk strategy"):
        get_strategy("nope")


def test_rrf_rewards_agreement_between_lists():
    fused = rrf([["a", "b", "c"], ["c", "a", "d"]], k=60)
    assert [key for key, _ in fused] == ["a", "c", "b", "d"]
    assert fused[0][1] == pytest.approx(1 / 61 + 1 / 62)
    assert rrf([]) == []


def test_best_per_item_keeps_first_chunk_of_each_title():
    hits = [
        Hit(n, item, str(item), "t", "u", 0, "x", 1.0) for n, item in enumerate([7, 7, 8, 7, 9])
    ]
    assert [(hit.chunk_id, hit.item_id) for hit in best_per_item(hits)] == [(0, 7), (2, 8), (4, 9)]


def test_metrics():
    ranked = ["a", "b", "c", "d"]
    assert recall_at_k(ranked, {"b", "z"}, 2) == 0.5
    assert recall_at_k(ranked, {"b", "z"}, 1) == 0.0
    assert reciprocal_rank(ranked, {"c", "d"}) == pytest.approx(1 / 3)
    assert reciprocal_rank(ranked, {"z"}) == 0.0
    assert ndcg_at_k(ranked, {"a"}, 10) == 1.0
    assert ndcg_at_k(ranked, {"b"}, 10) == pytest.approx(1 / math.log2(3))
    assert ndcg_at_k(["a", "b"], {"a", "b"}, 10) == 1.0
    assert ndcg_at_k(ranked, {"z"}, 10) == 0.0
    assert percentile([5, 1, 3, 2, 4], 0.5) == 3
    assert percentile([5, 1, 3, 2, 4], 0.95) == 5
    assert percentile([], 0.5) == 0.0


def test_hashing_embedder_is_deterministic_and_unit_length():
    embedder = HashingEmbedder(64)
    first, second = embedder.embed_documents(["a robot learns to love", "tax law for beginners"])
    assert embedder.embed_query("a robot learns to love") == first
    assert math.isclose(sum(v * v for v in first), 1.0)
    query = embedder.embed_query("robot love story")
    similarity = lambda vector: sum(a * b for a, b in zip(query, vector, strict=True))  # noqa: E731
    assert similarity(first) > similarity(second)
    assert OverlapReranker().score("robot love", ["robot in love", "taxes"]) == [2.0, 0.0]


def test_committed_gold_set_is_valid():
    from pathlib import Path

    gold = load_gold(Path(__file__).parent.parent / "evals/gold/retrieval.jsonl")
    assert len(gold) == 80
    assert len({question.id for question in gold}) == 80
    assert {question.tenant for question in gold} == {"series-demo", "movies-demo"}
    assert all(isinstance(question, GoldQuestion) for question in gold)


def test_verdict_requires_beating_both_single_methods():
    def score(method: str, value: float) -> Score:
        return Score("s", method, "all", 1, value, value, value, value, 1, 1)

    wins = [score("vector", 0.5), score("fts", 0.4), score("hybrid", 0.6)]
    assert verdict([*wins, score("hybrid + rerank", 0.7)], "s")[0] is True
    assert verdict([*wins, score("hybrid + rerank", 0.45)], "s")[0] is False
