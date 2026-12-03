"""Application settings, read from environment variables with the ADA_ prefix."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ADA_", env_file=".env", extra="ignore")

    env: str = "dev"
    database_url: str = "postgresql://ada@localhost:5433/ada"
    db_connect_timeout_s: int = 2
    # Connection for the request path, as the restricted role ada_app. Row-level
    # security applies to it. Empty falls back to database_url (no RLS, development).
    app_database_url: str = ""
    app_db_password: str = ""  # set on the ada_app role by `make migrate`
    # True: every request needs an API key and the key decides the tenant.
    auth_required: bool = True

    # Public dataset sources, used only by scripts/fetch_dataset.sh.
    tvmaze_api_url: str = "https://api.tvmaze.com"
    cmu_summaries_url: str = "https://www.cs.cmu.edu/~ark/personas/data/MovieSummaries.tar.gz"
    dataset_user_agent: str = "catalogue-dataset-fetch/0.1"

    # Google Sheets are read through the CSV export of a sheet shared by link.
    sheets_export_url: str = (
        "https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"
    )

    # A prune that would delete a larger share of a source's rows is refused.
    prune_max_delete_ratio: float = 0.5
    # Catalogue CSV files live here. The sync container sees only this directory.
    catalogue_dir: str = "data/catalogue"

    # Retrieval. Models are verified in docs/RESEARCH.md and compared on the gold set.
    embedding_model: str = "ibm-granite/granite-embedding-small-english-r2"
    embedding_dim: int = 384  # must match vector(N) in the catalogue_chunks table
    rerank_model: str = "jinaai/jina-reranker-v1-turbo-en"
    chunk_strategy: str = "s1200"
    model_cache_dir: str = "models/fastembed"
    model_threads: int | None = None  # None lets the runtime use every core
    search_candidates: int = 50  # per method, before fusion
    rrf_k: int = 60
    rerank_top_n: int = 30
    hnsw_ef_search: int = 100

    # Generation. Every model call goes through the gateway (LiteLLM).
    gateway_url: str = "http://localhost:4000"
    gateway_api_key: str = ""
    chat_model: str = "local"  # a model_name from gateway/config.yaml
    chat_models_allowed: str = "local,api"
    chat_timeout_s: float = 180.0
    prompt_version: str = "v1"
    chat_top_k: int = 5
    max_context_tokens: int = 1800
    max_output_tokens: int = 300
    max_answer_sentences: int = 4
    min_rerank_score: float | None = None
    tenant_daily_token_budget: int = 500_000
    redis_url: str = ""  # empty turns the response cache off
    cache_ttl_s: int = 3600

    # Observability
    log_json: bool = True
    log_level: str = "INFO"
    # OTLP over HTTP, without the /v1/traces suffix. Empty turns trace export off.
    # Langfuse: https://<host>/api/public/otel plus the two keys below.
    otlp_endpoint: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    # USD per million tokens as [input, output], keyed by gateway model name.
    model_prices: dict[str, list[float]] = {"local": [0.0, 0.0], "api": [0.10, 0.50]}

    # MCP server, served at /mcp. Hosts and origins allowed to call it.
    public_url: str = "http://localhost:8000"
    mcp_allowed_hosts: str = "localhost:8000,127.0.0.1:8000,localhost:*,127.0.0.1:*"
    mcp_allowed_origins: str = "http://localhost:8000,http://127.0.0.1:8000"

    # Media enrichment (Phase 9). See docs/MEDIA.md.
    media_dir: str = "data/media"
    media_sources: str = "media/sources.toml"
    media_user_agent: str = "ada-media-fetch/0.1 (https://github.com/Hercegman/ada-llm)"
    asr_model: str = "large-v3-turbo"  # a faster-whisper model name
    asr_threads: int = 0  # 0 lets CTranslate2 pick
    asr_beam_size: int = 5
    # Voice activity detection skips silence, but on films it also drops speech
    # under loud music. Measured on Tears of Steel: see docs/STATUS.md.
    asr_vad: bool = False
    whisper_cache_dir: str = "models/whisper"
    media_llm_model: str = "api"  # a model_name from gateway/config.yaml
    media_translate_to: str = "hr"  # comma separated language codes
    # Scene search is multilingual, so it has its own embedding model (384 dims).
    media_embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

    # Uploads. Local directory by default, any S3-compatible service when an endpoint is set.
    uploads_dir: str = "data/uploads"
    max_upload_bytes: int = 50_000_000
    s3_endpoint: str = ""  # host:port, without a scheme
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket: str = "ada-uploads"
    s3_secure: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
