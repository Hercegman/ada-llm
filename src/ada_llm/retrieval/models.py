"""Embedding and reranking models behind small interfaces.

An embedding turns text into a vector so that texts with similar meaning land
close together. A reranker (cross-encoder) reads the question and one candidate
together and scores how well they match: slower, but more accurate, so it only
reorders the short list that the cheap searches return.

The hashing embedder is a stand-in for tests and CI: no download, deterministic.
"""

import hashlib
import math
import re
from collections.abc import Sequence
from typing import Protocol

_WORD = re.compile(r"[a-z0-9]+")


class Embedder(Protocol):
    model: str
    dim: int

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class Reranker(Protocol):
    model: str

    def score(self, query: str, documents: Sequence[str]) -> list[float]: ...


def _unit(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [float(value) / norm for value in vector]


class HashingEmbedder:
    """Bag of words hashed into a fixed number of buckets. Only for tests."""

    def __init__(self, dim: int = 384) -> None:
        self.model = f"hashing-{dim}"
        self.dim = dim

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for word in _WORD.findall(text.lower()):
            digest = hashlib.sha256(word.encode()).digest()
            vector[int.from_bytes(digest[:4], "big") % self.dim] += 1.0
        return _unit(vector)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class OverlapReranker:
    """Scores by shared words. Only for tests."""

    model = "word-overlap"

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        wanted = set(_WORD.findall(query.lower()))
        return [float(len(wanted & set(_WORD.findall(doc.lower())))) for doc in documents]


class FastEmbedEmbedder:
    """ONNX models on CPU through fastembed. The model loads on first use."""

    def __init__(
        self,
        model: str,
        dim: int,
        *,
        cache_dir: str,
        threads: int | None = None,
        batch_size: int = 16,
    ) -> None:
        self.model = model
        self.dim = dim
        self._cache_dir = cache_dir
        self._threads = threads
        self._batch_size = batch_size
        self._engine = None

    def _load(self):
        if self._engine is None:
            from fastembed import TextEmbedding  # slow import, only when needed

            self._engine = TextEmbedding(
                model_name=self.model, cache_dir=self._cache_dir, threads=self._threads
            )
        return self._engine

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = self._load().passage_embed(list(texts), batch_size=self._batch_size)
        return [_unit(vector.tolist()) for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        return _unit(next(iter(self._load().query_embed(text))).tolist())


class FastEmbedReranker:
    def __init__(self, model: str, *, cache_dir: str, threads: int | None = None) -> None:
        self.model = model
        self._cache_dir = cache_dir
        self._threads = threads
        self._engine = None

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        if self._engine is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            self._engine = TextCrossEncoder(
                model_name=self.model, cache_dir=self._cache_dir, threads=self._threads
            )
        return [float(score) for score in self._engine.rerank(query, list(documents))]
