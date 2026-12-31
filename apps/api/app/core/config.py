"""Environment-based settings for the Daily Challenge API."""

import re
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator, model_validator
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
    automation_enabled: bool = False
    automation_database_url: SecretStr | None = None

    # Supabase authentication
    supabase_url: AnyHttpUrl | None = None
    supabase_jwt_audience: str = Field(default="authenticated", min_length=1)

    # Telegram connectivity (explicitly invoked; never used during startup)
    telegram_enabled: bool = False
    telegram_bot_token: SecretStr | None = None
    telegram_timeout_seconds: int = Field(default=10, ge=1, le=30)

    # Telegram inbound webhook. Secrets are separate from the Bot API token.
    telegram_webhook_enabled: bool = False
    telegram_webhook_bot_id: int | None = Field(default=None, ge=1, le=2**63 - 1)
    telegram_bot_username: str | None = None
    telegram_webhook_secret_current: SecretStr | None = None
    telegram_webhook_secret_previous: SecretStr | None = None
    telegram_webhook_secret_previous_expires_at: datetime | None = None
    telegram_link_token_pepper: SecretStr | None = None
    telegram_link_token_pepper_version: str = Field(
        default="v1", min_length=1, max_length=32
    )
    telegram_webhook_rate_limit_requests: int = Field(default=60, ge=1, le=10_000)
    telegram_webhook_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    telegram_inbound_claim_lease_seconds: int = Field(default=300, ge=30, le=3600)

    @field_validator("telegram_webhook_bot_id", mode="before")
    @classmethod
    def validate_webhook_bot_id_input(cls, value: object) -> object:
        """Reject booleans and nondecimal account IDs before integer coercion."""
        if isinstance(value, bool):
            raise ValueError("Telegram webhook bot ID must be a positive integer.")
        if isinstance(value, str) and not re.fullmatch(r"[1-9][0-9]{0,18}", value):
            raise ValueError("Telegram webhook bot ID must be a positive integer.")
        return value

    @field_validator(
        "telegram_webhook_secret_current", "telegram_webhook_secret_previous"
    )
    @classmethod
    def validate_webhook_secret(cls, value: SecretStr | None) -> SecretStr | None:
        """Require a strong Telegram-compatible webhook secret when supplied."""
        if value is None:
            return None
        secret = value.get_secret_value()
        if not re.fullmatch(r"[A-Za-z0-9_-]{43,256}", secret):
            raise ValueError("Telegram webhook secret must be a base64url secret.")
        return value

    @field_validator("telegram_link_token_pepper")
    @classmethod
    def validate_link_token_pepper(cls, value: SecretStr | None) -> SecretStr | None:
        """Require a dedicated base64url pepper for private link proofs."""
        if value is None:
            return None
        pepper = value.get_secret_value()
        if not re.fullmatch(r"[A-Za-z0-9_-]{43,256}", pepper):
            raise ValueError("Telegram link-token pepper must be a base64url secret.")
        return value

    @field_validator("telegram_link_token_pepper_version")
    @classmethod
    def validate_link_token_pepper_version(cls, value: str) -> str:
        version = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", version):
            raise ValueError("Telegram link-token pepper version is invalid.")
        return version

    @field_validator("telegram_bot_username")
    @classmethod
    def validate_telegram_bot_username(cls, value: str | None) -> str | None:
        """Validate the trusted bot username used to build private deep links."""
        if value is None:
            return None
        username = value.removeprefix("@").strip()
        if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
            raise ValueError("Telegram bot username is invalid.")
        return username

    @model_validator(mode="after")
    def validate_webhook_rotation(self) -> "Settings":
        """Keep paired previous-secret configuration within the approved overlap."""
        previous = self.telegram_webhook_secret_previous
        expiry = self.telegram_webhook_secret_previous_expires_at
        if (previous is None) != (expiry is None):
            raise ValueError(
                "Previous Telegram webhook secret and expiry must be paired."
            )
        if expiry is not None:
            if expiry.tzinfo is None or expiry.utcoffset() is None:
                raise ValueError(
                    "Previous Telegram webhook secret expiry must include a timezone."
                )
            if (
                previous is not None
                and previous == self.telegram_webhook_secret_current
            ):
                raise ValueError(
                    "Current and previous Telegram webhook secrets must differ."
                )
            now = datetime.now(UTC)
            if expiry.astimezone(UTC) > now + timedelta(hours=24):
                raise ValueError(
                    "Telegram webhook secret overlap cannot exceed 24 hours."
                )
        return self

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
