"""Environment-based settings for the Daily Challenge API."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="DAILY_CHALLENGE_",
        extra="ignore",
    )

    app_name: str = "Daily Challenge API"
    app_version: str = "0.1.0"
    environment: Literal["development", "testing", "production"] = "development"
    debug: bool = False
    database_url: SecretStr | None = None


@lru_cache
def get_settings() -> Settings:
    """Return cached settings so the application uses one consistent config."""
    return Settings()
