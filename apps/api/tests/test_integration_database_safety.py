"""Pure unit tests for integration database opt-ins and URL safety checks."""

from collections.abc import Mapping
from typing import Any

import pytest

from tests.integration_support.database import (
    ALLOW_DESTRUCTIVE_ENV,
    DATABASE_URL_ENV,
    RUN_ENV,
    SYSTEM_IDENTIFIER_ENV,
    IntegrationSafetyError,
    load_integration_target,
    require_permission_denied,
    restore_expected_revision,
    run_alembic,
    run_cleanup_preserving_failure,
    verify_dbapi_connection,
    verify_integration_database,
    verify_integration_lock,
)

VALID_ENV = {
    RUN_ENV: "1",
    ALLOW_DESTRUCTIVE_ENV: "0",
    DATABASE_URL_ENV: "postgresql://postgres:local%40only@127.0.0.1:55322/postgres",
    SYSTEM_IDENTIFIER_ENV: "7312345678901234567",
}


def test_valid_explicit_target_is_normalized_without_printing_password() -> None:
    target = load_integration_target(VALID_ENV)
    assert target.url.drivername == "postgresql+psycopg"
    assert target.url.host == "127.0.0.1"
    assert target.url.port == 55322
    assert target.url.password == "local@only"
    assert target.system_identifier == VALID_ENV[SYSTEM_IDENTIFIER_ENV]
    assert "local@only" not in repr(target.url)


@pytest.mark.parametrize(
    "changes",
    [
        {RUN_ENV: "0"},
        {RUN_ENV: "true"},
        {DATABASE_URL_ENV: ""},
        {DATABASE_URL_ENV: "postgresql://postgres:secret@remote.example/postgres"},
        {DATABASE_URL_ENV: "postgresql://postgres:secret@localhost:55322/postgres"},
        {DATABASE_URL_ENV: "postgresql://postgres:secret@127.0.0.1:54322/postgres"},
        {DATABASE_URL_ENV: "postgresql://postgres:secret@127.0.0.1:55322/other"},
        {DATABASE_URL_ENV: "mysql://postgres:secret@127.0.0.1:55322/postgres"},
        {
            DATABASE_URL_ENV: "postgresql://postgres:secret@127.0.0.1:55322/postgres"
            "?host=remote.example"
        },
        {
            DATABASE_URL_ENV: "postgresql://postgres:secret@127.0.0.1:55322/postgres"
            "#remote"
        },
        {SYSTEM_IDENTIFIER_ENV: ""},
        {SYSTEM_IDENTIFIER_ENV: "not-a-system-id"},
    ],
)
def test_unsafe_target_configuration_is_rejected(changes: Mapping[str, str]) -> None:
    environment = {**VALID_ENV, **changes}
    with pytest.raises(IntegrationSafetyError):
        load_integration_target(environment)


def test_remote_development_url_is_never_a_fallback() -> None:
    environment = {
        RUN_ENV: "1",
        SYSTEM_IDENTIFIER_ENV: VALID_ENV[SYSTEM_IDENTIFIER_ENV],
        "DAILY_CHALLENGE_DATABASE_URL": "postgresql://remote.example/project",
    }
    with pytest.raises(IntegrationSafetyError, match=DATABASE_URL_ENV):
        load_integration_target(environment)


def test_destructive_suite_needs_its_separate_opt_in() -> None:
    with pytest.raises(IntegrationSafetyError, match=ALLOW_DESTRUCTIVE_ENV):
        load_integration_target(VALID_ENV, destructive=True)


def test_destructive_suite_accepts_both_explicit_opt_ins() -> None:
    environment = {**VALID_ENV, ALLOW_DESTRUCTIVE_ENV: "1"}
    assert load_integration_target(environment, destructive=True).url.port == 55322


class FakeResult:
    def __init__(self, value: dict[str, Any]):
        self.value = value

    def mappings(self) -> "FakeResult":
        return self

    def one(self) -> dict[str, Any]:
        return self.value


class FakeConnection:
    def __init__(self, value: dict[str, Any]):
        self.value = value

    def execute(self, statement: Any) -> FakeResult:
        return FakeResult(self.value)


def identity_row(**changes: Any) -> dict[str, Any]:
    return {
        "database_name": "postgres",
        "current_role": "postgres",
        "session_role": "postgres",
        "system_identifier": VALID_ENV[SYSTEM_IDENTIFIER_ENV],
        "auth_schema_exists": True,
        "auth_users_exists": True,
        **changes,
    }


def test_database_identity_requires_exact_cluster_and_auth_schema() -> None:
    target = load_integration_target(VALID_ENV)
    verify_integration_database(FakeConnection(identity_row()), target)
    for changes in (
        {"database_name": "other"},
        {"current_role": "service_role"},
        {"system_identifier": "123"},
        {"auth_schema_exists": False},
        {"auth_users_exists": False},
    ):
        with pytest.raises(IntegrationSafetyError):
            verify_integration_database(FakeConnection(identity_row(**changes)), target)


class FakeCursor:
    def __init__(self, values: tuple):
        self.values = values

    def execute(self, statement: str) -> None:
        self.statement = statement

    def fetchone(self) -> tuple:
        return self.values

    def close(self) -> None:
        pass


class FakeDBAPIConnection:
    def __init__(self, values: tuple):
        self.values = values
        self.rollbacks = 0

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.values)

    def rollback(self) -> None:
        self.rollbacks += 1


def identity_values(system_identifier: str) -> tuple:
    return ("postgres", "postgres", "postgres", system_identifier, True, True)


def test_physical_connection_identity_success_and_cleanup() -> None:
    target = load_integration_target(VALID_ENV)
    dbapi = FakeDBAPIConnection(identity_values(target.system_identifier))
    verify_dbapi_connection(dbapi, target)
    assert dbapi.rollbacks == 1


def test_physical_connection_identity_failure_is_closed_and_rolled_back() -> None:
    target = load_integration_target(VALID_ENV)
    dbapi = FakeDBAPIConnection(identity_values("999"))
    with pytest.raises(IntegrationSafetyError, match="cluster identity"):
        verify_dbapi_connection(dbapi, target)
    assert dbapi.rollbacks == 1


def test_recovery_upgrades_once_and_verifies_final_state() -> None:
    calls: list[str] = []
    revision = iter(["0001_empty_baseline", "0002_user_profiles"])
    restore_expected_revision(
        lambda: (calls.append("revision"), next(revision))[1],
        lambda: calls.append("identity"),
        lambda: calls.append("upgrade"),
        lambda: calls.append("final"),
    )
    assert calls == ["identity", "revision", "upgrade", "identity", "final"]


@pytest.mark.parametrize("failure_at", ["revision", "identity", "upgrade", "final"])
def test_recovery_fails_closed_when_a_step_fails(failure_at: str) -> None:
    def step(name: str) -> None:
        if name == failure_at:
            raise RuntimeError(name)

    with pytest.raises(RuntimeError, match=failure_at):
        restore_expected_revision(
            lambda: (step("revision"), "0001_empty_baseline")[1],
            lambda: step("identity"),
            lambda: step("upgrade"),
            lambda: step("final"),
        )


def test_cleanup_failure_does_not_mask_primary_failure() -> None:
    with pytest.raises(ValueError, match="original") as caught:
        try:
            raise ValueError("original")
        finally:
            run_cleanup_preserving_failure(
                lambda: (_ for _ in ()).throw(OSError("cleanup"))
            )
    assert any("cleanup" in note for note in caught.value.__notes__)


def test_cleanup_failure_is_reported_without_primary_failure() -> None:
    with pytest.raises(RuntimeError, match="cleanup"):
        run_cleanup_preserving_failure(
            lambda: (_ for _ in ()).throw(OSError("cleanup"))
        )


def test_identity_failure_prevents_migration_callback() -> None:
    target = load_integration_target(VALID_ENV)
    called = False

    def migration() -> None:
        nonlocal called
        called = True

    with pytest.raises(IntegrationSafetyError):
        verify_integration_database(
            FakeConnection(identity_row(system_identifier="wrong")), target
        )
        migration()
    assert called is False


def test_alembic_wrapper_ends_identity_transaction_before_operation() -> None:
    target = load_integration_target(VALID_ENV)

    class TransactionConnection(FakeConnection):
        active = False

        def in_transaction(self) -> bool:
            return self.active

        def rollback(self) -> None:
            self.active = False

        def execute(self, statement: Any) -> FakeResult:
            self.active = True
            return super().execute(statement)

    connection = TransactionConnection(identity_row())
    called = []
    run_alembic(connection, target, lambda config: called.append(connection.active))
    assert called == [False]
    assert connection.active is False


def test_alembic_wrapper_rejects_caller_transaction() -> None:
    target = load_integration_target(VALID_ENV)
    connection = FakeConnection(identity_row())
    connection.in_transaction = lambda: True  # type: ignore[attr-defined]
    with pytest.raises(IntegrationSafetyError, match="caller-owned"):
        run_alembic(connection, target, lambda _: pytest.fail("must not run"))


def test_alembic_wrapper_rolls_back_failed_operation() -> None:
    target = load_integration_target(VALID_ENV)

    class TransactionConnection(FakeConnection):
        active = False
        rollbacks = 0

        def in_transaction(self) -> bool:
            return self.active

        def rollback(self) -> None:
            self.active = False
            self.rollbacks += 1

        def execute(self, statement: Any) -> FakeResult:
            self.active = True
            return super().execute(statement)

    connection = TransactionConnection(identity_row())

    def fail(_config: Any) -> None:
        connection.active = True
        raise ValueError("migration failed")

    with pytest.raises(ValueError, match="migration failed"):
        run_alembic(connection, target, fail)
    assert connection.active is False
    assert connection.rollbacks == 2


@pytest.mark.parametrize("lock_state", [False, "connection-lost"])
def test_lost_integration_lock_stops_before_mutation(lock_state: Any) -> None:
    class LockConnection:
        def execute(self, statement: Any) -> Any:
            if lock_state == "connection-lost":
                raise OSError("connection lost")

            class Result:
                def scalar_one(self) -> bool:
                    return lock_state

            return Result()

        def rollback(self) -> None:
            pass

    writes: list[str] = []
    with pytest.raises(IntegrationSafetyError, match="stop before further writes"):
        verify_integration_lock(LockConnection())  # type: ignore[arg-type]
        writes.append("DELETE")
    assert writes == []


@pytest.mark.parametrize("sqlstate", ["23505", "23503", "42601", "08006"])
def test_non_permission_database_errors_do_not_count_as_denial(sqlstate: str) -> None:
    from sqlalchemy.exc import DBAPIError

    class Orig:
        pgcode = sqlstate

    error = DBAPIError("statement", {}, Orig(), False)
    with pytest.raises(DBAPIError):
        require_permission_denied(error)


def test_sqlstate_42501_is_the_only_accepted_permission_denial() -> None:
    from sqlalchemy.exc import DBAPIError

    class Orig:
        sqlstate = "42501"

    require_permission_denied(DBAPIError("statement", {}, Orig(), False))
