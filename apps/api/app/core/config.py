"""Environment-based settings for the Daily Challenge API."""

from functools import lru_cache
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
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

    # Database
    database_url: SecretStr | None = None

    # Supabase authentication
    supabase_url: AnyHttpUrl | None = None
    supabase_jwt_audience: str = Field(default="authenticated", min_length=1)

    # Telegram connectivity (explicitly invoked; never used during startup)
    telegram_enabled: bool = False
    telegram_bot_token: SecretStr | None = None
    telegram_timeout_seconds: int = Field(default=10, ge=1, le=30)

    @field_validator("supabase_url")
    @classmethod
    def validate_supabase_url(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        """Accept only origin URLs over HTTPS, except local development hosts."""
        if value is None:
            return None
        if value.username or value.password:
            raise ValueError("Supabase URL must not contain credentials.")
        if value.path not in ("", "/") or value.query or value.fragment:
            raise ValueError("Supabase URL must be a project origin without a path.")
        if value.scheme != "https" and value.host not in {
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            raise ValueError("Supabase URL must use HTTPS outside local development.")
        return value

    @field_validator("supabase_jwt_audience")
    @classmethod
    def validate_supabase_jwt_audience(cls, value: str) -> str:
        """Trim the audience setting and reject a blank value."""
        audience = value.strip()
        if not audience:
            raise ValueError("Supabase JWT audience must not be blank.")
        return audience

    @property
    def supabase_issuer(self) -> str | None:
        """Derive the Auth JWT issuer from the configured project origin."""
        if self.supabase_url is None:
            return None
        return f"{str(self.supabase_url).rstrip('/')}/auth/v1"

    @property
    def supabase_jwks_url(self) -> str | None:
        """Derive the JWKS endpoint from the configured project origin."""
        issuer = self.supabase_issuer
        if issuer is None:
            return None
        return f"{issuer}/.well-known/jwks.json"


@lru_cache
def get_settings() -> Settings:
    """Return cached settings so the application uses one consistent config."""
    return Settings()
