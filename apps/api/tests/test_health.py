"""Tests for the version 1 health endpoint and application configuration."""

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def test_health_endpoint_returns_ok() -> None:
    """The standalone process health route returns the documented payload."""
    client = TestClient(create_app(Settings(_env_file=None)))

    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_endpoint_is_in_openapi() -> None:
    """The health route appears in the generated API schema."""
    test_app = create_app(Settings(_env_file=None))

    schema = test_app.openapi()

    assert "/api/v1/health" in schema["paths"]


def test_application_factory_uses_explicit_settings() -> None:
    """The factory applies explicit metadata and debug settings."""
    settings = Settings(
        _env_file=None,
        app_name="Daily Challenge API Test",
        app_version="9.8.7",
        environment="testing",
        debug=True,
    )

    test_app = create_app(settings)

    assert test_app.title == "Daily Challenge API Test"
    assert test_app.version == "9.8.7"
    assert test_app.debug is True


def test_debug_defaults_to_disabled_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production settings do not automatically enable debug mode."""
    monkeypatch.delenv("DAILY_CHALLENGE_DEBUG", raising=False)
    settings = Settings(_env_file=None, environment="production")

    test_app = create_app(settings)

    assert settings.debug is False
    assert test_app.debug is False
