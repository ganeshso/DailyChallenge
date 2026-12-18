"""Isolated tests for database setup and connectivity behavior."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.api.v1 import health
from app.core import database
from app.core.config import Settings
from app.main import create_app


def test_database_url_is_loaded_as_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    """The prefixed environment setting is available without exposing its value."""
    monkeypatch.setenv(
        "DAILY_CHALLENGE_DATABASE_URL",
        "postgresql://user:password@localhost/database",
    )

    settings = Settings(_env_file=None)

    assert settings.database_url is not None
    assert "password" not in str(settings.database_url)
    assert settings.database_url.get_secret_value().endswith("/database")


def test_missing_database_url_has_safe_actionable_message() -> None:
    """Missing database configuration tells the operator which setting to add."""
    with pytest.raises(database.DatabaseConfigurationError) as error:
        database.get_database_engine(Settings(_env_file=None))

    assert "DAILY_CHALLENGE_DATABASE_URL" in str(error.value)
    assert "password" not in str(error.value)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://user:secret@localhost:invalid/database",
        "mysql://user:secret@localhost/database",
    ],
)
def test_invalid_database_url_is_rejected_without_leaking_credentials(
    url: str,
) -> None:
    """Invalid or unsupported URLs fail with a sanitized configuration error."""
    settings = Settings(_env_file=None, database_url=url)

    with pytest.raises(database.DatabaseConfigurationError) as error:
        database.get_database_engine(settings)

    assert "secret" not in str(error.value)
    assert "localhost" not in str(error.value)


def test_engine_is_created_lazily_and_uses_psycopg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Engine construction does not connect and selects the psycopg 3 driver."""
    calls: list[tuple[Any, dict[str, Any]]] = []
    expected_engine = object()

    def fake_create_engine(url: Any, **kwargs: Any) -> object:
        calls.append((url, kwargs))
        return expected_engine

    database._create_engine.cache_clear()
    monkeypatch.setattr(database, "create_engine", fake_create_engine)
    settings = Settings(
        _env_file=None,
        database_url="postgresql://user:password@localhost/database?sslmode=require",
    )

    engine = database.get_database_engine(settings)

    assert engine is expected_engine
    assert len(calls) == 1
    assert calls[0][0].drivername == "postgresql+psycopg"
    assert calls[0][1] == {
        "pool_pre_ping": True,
        "hide_parameters": True,
        "connect_args": {"connect_timeout": 10},
    }
    database._create_engine.cache_clear()


def test_session_factory_uses_engine_and_closes_request_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dependency yields one session and closes it on request teardown."""

    class FakeSession:
        closed = False

        def close(self) -> None:
            self.closed = True

    class FakeFactory:
        session = FakeSession()

        def __call__(self) -> FakeSession:
            return self.session

    factory = FakeFactory()
    monkeypatch.setattr(database, "get_session_factory", lambda: factory)
    dependency: Generator[Session, None, None] = database.get_db_session()

    assert next(dependency) is factory.session
    dependency.close()

    assert factory.session.closed is True


def test_session_factory_is_reusable_and_does_not_expire_on_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The factory binds the configured engine using the selected lifecycle."""
    fake_engine = object()
    monkeypatch.setattr(
        database, "get_database_engine", lambda settings=None: fake_engine
    )

    factory = database.get_session_factory(Settings(_env_file=None))
    reused_factory = database.get_session_factory(Settings(_env_file=None))

    assert reused_factory is factory
    assert factory.kw["bind"] is fake_engine
    assert factory.kw["expire_on_commit"] is False
    assert issubclass(factory.class_, Session)


class FakeResult:
    def scalar_one(self) -> int:
        return 1


class FakeConnection:
    def execute(self, query: Any) -> FakeResult:
        assert str(query) == "SELECT 1"
        return FakeResult()


class FakeEngine:
    @contextmanager
    def connect(self) -> Generator[FakeConnection, None, None]:
        yield FakeConnection()


def test_connectivity_check_runs_lightweight_query() -> None:
    """A successful SELECT 1 reports an available database."""
    assert database.check_database_connectivity(FakeEngine()) is True


class FailingEngine:
    @contextmanager
    def connect(self) -> Generator[None, None, None]:
        raise OperationalError(
            "connect",
            None,
            Exception("password=secret host=private.example"),
        )
        yield


def test_connectivity_failure_is_logged_without_sensitive_details(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failures log the exception type but not its message or traceback."""
    assert database.check_database_connectivity(FailingEngine()) is False

    assert "OperationalError" in caplog.text
    assert "password=secret" not in caplog.text
    assert "private.example" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_database_health_returns_sanitized_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Database health returns only status when its query succeeds."""
    monkeypatch.setattr(health, "get_database_engine", lambda: FakeEngine())
    client = TestClient(create_app(Settings(_env_file=None)))

    response = client.get("/api/v1/health/database")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("failure", ["configuration", "connection"])
def test_database_health_hides_configuration_and_connection_details(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Database health failures do not return secrets, hosts, or driver errors."""
    if failure == "configuration":

        def fail_configuration() -> None:
            raise database.DatabaseConfigurationError(
                "bad password=secret at private.example"
            )

        monkeypatch.setattr(health, "get_database_engine", fail_configuration)
    else:
        monkeypatch.setattr(health, "get_database_engine", lambda: object())
        monkeypatch.setattr(health, "check_database_connectivity", lambda engine: False)
    client = TestClient(create_app(Settings(_env_file=None)))

    response = client.get("/api/v1/health/database")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert "secret" not in response.text
    assert "private.example" not in response.text


def test_process_health_remains_independent_of_database() -> None:
    """The original health check remains successful without DB configuration."""
    client = TestClient(create_app(Settings(_env_file=None)))

    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
