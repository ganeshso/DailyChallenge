"""Shared guarded PostgreSQL fixtures for future DailyChallenge modules."""

import os
from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.orm import Session

from alembic import command
from tests.integration_support.database import (
    IntegrationTarget,
    create_integration_engine,
    load_integration_target,
    run_alembic,
    run_cleanup_preserving_failure,
    verify_integration_database,
    verify_integration_lock,
)


@pytest.fixture(scope="session")
def integration_target() -> IntegrationTarget:
    """Require explicit opt-in and an exact local connection destination."""
    return load_integration_target(os.environ)


@pytest.fixture(scope="session")
def integration_lock(integration_target: IntegrationTarget) -> Generator:
    """Hold the cooperating-run advisory lock on a dedicated connection."""
    engine = create_integration_engine(integration_target)
    connection = engine.connect()
    try:
        verify_integration_database(connection, integration_target)
        connection.rollback()
        acquired = connection.execute(
            text("SELECT pg_try_advisory_lock(420042)")
        ).scalar_one()
        connection.rollback()
        if not acquired:
            raise RuntimeError(
                "Another integration session holds the exclusive test lock."
            )
        connection.rollback()
        yield connection
    finally:
        if connection.in_transaction():
            connection.rollback()
        if not connection.closed:
            try:
                connection.execute(text("SELECT pg_advisory_unlock(420042)"))
                connection.rollback()
            except Exception:
                pass
            connection.close()
        engine.dispose()


@pytest.fixture(scope="session")
def integration_engine(
    integration_target: IntegrationTarget, integration_lock
) -> Generator[Engine, None, None]:
    """Yield a target-validated engine while the integration lock is held."""
    engine = create_integration_engine(integration_target)

    def check_lock_before_write(
        _connection, _cursor, statement, _parameters, _context, _executemany
    ) -> None:
        words = statement.lstrip().split(maxsplit=1)
        first_word = words[0].upper() if words else ""
        if first_word in {
            "INSERT",
            "UPDATE",
            "DELETE",
            "MERGE",
            "CREATE",
            "ALTER",
            "DROP",
            "TRUNCATE",
            "GRANT",
            "REVOKE",
        }:
            verify_integration_lock(integration_lock)

    event.listen(engine, "before_cursor_execute", check_lock_before_write)
    try:
        with engine.connect() as connection:
            verify_integration_database(connection, integration_target)
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def migrated_integration_engine(integration_engine: Engine, integration_lock) -> Engine:
    """Apply the current Alembic head only to the guarded local test database."""
    target = load_integration_target(os.environ)
    verify_integration_lock(integration_lock)
    with integration_engine.connect() as connection:
        run_alembic(connection, target, lambda config: command.upgrade(config, "head"))
    return integration_engine


@pytest.fixture(scope="session")
def destructive_integration_engine(
    integration_engine: Engine,
) -> Generator[Engine, None, None]:
    """Require both opt-ins and verify cluster identity for lifecycle tests."""
    load_integration_target(os.environ, destructive=True)
    yield integration_engine


@pytest.fixture
def integration_session(
    migrated_integration_engine: Engine,
    integration_lock,
) -> Generator[Session, None, None]:
    """Provide one rollback-only transaction for isolated integration data."""
    with Session(migrated_integration_engine) as session:
        verify_integration_lock(integration_lock)
        transaction = session.begin()
        try:
            yield session
        finally:
            if transaction.is_active:
                run_cleanup_preserving_failure(transaction.rollback)


@pytest.fixture
def auth_identity(integration_session: Session) -> UUID:
    """Insert one unique synthetic local Auth identity inside the test transaction."""
    identity = uuid4()
    email = f"dc-integration-{identity}@example.test"
    integration_session.execute(
        text("""
            INSERT INTO auth.users
                (id, aud, role, email, raw_app_meta_data, raw_user_meta_data,
                 created_at, updated_at, is_anonymous)
            VALUES
                (:id, 'authenticated', 'authenticated', :email,
                 CAST('{}' AS jsonb), CAST('{}' AS jsonb), now(), now(), false)
        """),
        {"id": identity, "email": email},
    )
    return identity


@pytest.fixture
def profile_identity(integration_session: Session, auth_identity: UUID) -> UUID:
    """Create one default-status profile linked to this test's synthetic identity."""
    integration_session.execute(
        text("INSERT INTO user_profiles (id, display_name) VALUES (:id, 'Test User')"),
        {"id": auth_identity},
    )
    return auth_identity
