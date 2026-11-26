"""Application settings, read from environment variables with the ADA_ prefix."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ADA_", env_file=".env", extra="ignore")

    env: str = "dev"
    database_url: str = "postgresql://ada@localhost:5433/ada"
    db_connect_timeout_s: int = 2


@lru_cache
def get_settings() -> Settings:
    return Settings()
