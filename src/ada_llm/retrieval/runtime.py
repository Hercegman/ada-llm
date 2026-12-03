"""Build the configured models and search settings from application settings."""

from functools import lru_cache

from ada_llm.config import Settings, get_settings
from ada_llm.retrieval.chunking import STRATEGIES, Strategy
from ada_llm.retrieval.models import Embedder, FastEmbedEmbedder, FastEmbedReranker, Reranker
from ada_llm.retrieval.search import SearchConfig


def get_strategy(name: str) -> Strategy:
    if name not in STRATEGIES:
        raise ValueError(f"Unknown chunk strategy {name!r}. Known: {', '.join(STRATEGIES)}")
    return STRATEGIES[name]


def make_embedder(settings: Settings, model: str | None = None) -> Embedder:
    return FastEmbedEmbedder(
        model or settings.embedding_model,
        settings.embedding_dim,
        cache_dir=settings.model_cache_dir,
        threads=settings.model_threads,
    )


def make_reranker(settings: Settings, model: str | None = None) -> Reranker:
    return FastEmbedReranker(
        model or settings.rerank_model,
        cache_dir=settings.model_cache_dir,
        threads=settings.model_threads,
    )


def search_config(settings: Settings, strategy: str | None = None) -> SearchConfig:
    return SearchConfig(
        strategy=get_strategy(strategy or settings.chunk_strategy).name,
        candidates=settings.search_candidates,
        rrf_k=settings.rrf_k,
        rerank_top_n=settings.rerank_top_n,
        ef_search=settings.hnsw_ef_search,
    )


@lru_cache
def default_embedder() -> Embedder:
    """One loaded model per process. Loading takes seconds, so it is shared."""
    return make_embedder(get_settings())


@lru_cache
def default_reranker() -> Reranker:
    return make_reranker(get_settings())


@lru_cache
def default_media_embedder() -> Embedder:
    """Scene search is multilingual, so it uses its own model."""
    settings = get_settings()
    return make_embedder(settings, settings.media_embedding_model)
