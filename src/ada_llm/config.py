"""Application settings, read from environment variables with the ADA_ prefix."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ADA_", env_file=".env", extra="ignore")

    env: str = "dev"
    database_url: str = "postgresql://ada@localhost:5433/ada"
    db_connect_timeout_s: int = 2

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
