"""Fail-closed configuration and identity checks for local DB integration tests."""

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import URL, Connection, make_url

RUN_ENV = "DAILY_CHALLENGE_RUN_INTEGRATION_TESTS"
ALLOW_DESTRUCTIVE_ENV = "DAILY_CHALLENGE_ALLOW_DESTRUCTIVE_TESTS"
DATABASE_URL_ENV = "DAILY_CHALLENGE_TEST_DATABASE_URL"
SYSTEM_IDENTIFIER_ENV = "DAILY_CHALLENGE_TEST_POSTGRES_SYSTEM_IDENTIFIER"
APPROVED_HOST = "127.0.0.1"
APPROVED_PORT = 55322
APPROVED_DATABASE = "postgres"
APPROVED_USER = "postgres"


class IntegrationSafetyError(RuntimeError):
    """Raised when a PostgreSQL test target cannot be proven safe."""


@dataclass(frozen=True, slots=True)
class IntegrationTarget:
    """Validated local URL and cluster identity expected for this test run."""

    url: URL
    system_identifier: str


def _is_enabled(value: str | None) -> bool:
    return value == "1"


def load_integration_target(
    environ: Mapping[str, str], *, destructive: bool = False
) -> IntegrationTarget:
    """Validate explicit opt-ins, URL destination, and pinned cluster identity."""
    if not _is_enabled(environ.get(RUN_ENV)):
        raise IntegrationSafetyError(f"Set {RUN_ENV}=1 to opt in explicitly.")
    if destructive and not _is_enabled(environ.get(ALLOW_DESTRUCTIVE_ENV)):
        raise IntegrationSafetyError(
            f"Set {ALLOW_DESTRUCTIVE_ENV}=1 for migration lifecycle tests."
        )

    raw_url = environ.get(DATABASE_URL_ENV)
    if not raw_url:
        raise IntegrationSafetyError(f"{DATABASE_URL_ENV} is required.")
    try:
        url = make_url(raw_url)
    except Exception:
        raise IntegrationSafetyError(
            f"{DATABASE_URL_ENV} is not a valid PostgreSQL URL."
        ) from None

    if url.drivername not in ("postgresql", "postgresql+psycopg"):
        raise IntegrationSafetyError("Integration target must use PostgreSQL.")
    if url.host != APPROVED_HOST or url.port != APPROVED_PORT:
        raise IntegrationSafetyError(
            f"Integration target must use {APPROVED_HOST}:{APPROVED_PORT}."
        )
    if url.username != APPROVED_USER or url.database != APPROVED_DATABASE:
        raise IntegrationSafetyError(
            "Integration target must use the dedicated local postgres database role."
        )
    if url.query or "#" in raw_url:
        raise IntegrationSafetyError(
            "Integration URL query and fragment parameters are not allowed."
        )

    if not url.password:
        raise IntegrationSafetyError("Integration database password is required.")

    identifier = environ.get(SYSTEM_IDENTIFIER_ENV, "")
    if not identifier.isdecimal() or len(identifier) > 20 or int(identifier) <= 0:
        raise IntegrationSafetyError(
            f"{SYSTEM_IDENTIFIER_ENV} must contain the verified local cluster "
            "identifier."
        )
    return IntegrationTarget(
        url=url.set(drivername="postgresql+psycopg"),
        system_identifier=identifier,
    )


def create_integration_engine(target: IntegrationTarget) -> Engine:
    """Create an engine only from a previously validated dedicated URL."""
    engine = create_engine(
        target.url,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": 5},
    )
    event.listen(
        engine, "connect", lambda dbapi, _: verify_dbapi_connection(dbapi, target)
    )
    return engine


def _validate_identity(identity: Mapping[str, Any], target: IntegrationTarget) -> None:
    if identity["database_name"] != APPROVED_DATABASE:
        raise IntegrationSafetyError(
            "Connected database name is not the local test database."
        )
    if (
        identity["current_role"] != APPROVED_USER
        or identity["session_role"] != APPROVED_USER
    ):
        raise IntegrationSafetyError(
            "Connected database role is not the local test role."
        )
    if str(identity["system_identifier"]) != target.system_identifier:
        raise IntegrationSafetyError(
            "PostgreSQL cluster identity does not match the pinned local instance."
        )
    if not identity["auth_schema_exists"] or not identity["auth_users_exists"]:
        raise IntegrationSafetyError(
            "The expected local Supabase Auth schema is unavailable."
        )


def verify_dbapi_connection(dbapi_connection: Any, target: IntegrationTarget) -> None:
    """Validate each newly opened physical connection and leave no open transaction."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("""SELECT current_database(), current_user, session_user,
            (SELECT system_identifier::text FROM pg_control_system()),
            EXISTS (SELECT 1 FROM pg_namespace WHERE nspname='auth'),
            to_regclass('auth.users') IS NOT NULL""")
        values = cursor.fetchone()
        _validate_identity(
            dict(
                zip(
                    (
                        "database_name",
                        "current_role",
                        "session_role",
                        "system_identifier",
                        "auth_schema_exists",
                        "auth_users_exists",
                    ),
                    values,
                )
            ),
            target,
        )
    except Exception as exc:
        dbapi_connection.rollback()
        if isinstance(exc, IntegrationSafetyError):
            raise
        raise IntegrationSafetyError(
            "Cannot establish the dedicated local PostgreSQL instance identity."
        ) from None
    finally:
        cursor.close()
    dbapi_connection.rollback()


def verify_integration_database(
    connection: Connection, target: IntegrationTarget
) -> None:
    """Prove local database role, Auth schema, and exact PostgreSQL cluster ID."""
    try:
        identity = (
            connection.execute(
                text("""
                SELECT current_database() AS database_name,
                       current_user AS current_role,
                       session_user AS session_role,
                       (SELECT system_identifier::text FROM pg_control_system())
                           AS system_identifier,
                       EXISTS (SELECT 1 FROM pg_namespace WHERE nspname='auth')
                           AS auth_schema_exists,
                       to_regclass('auth.users') IS NOT NULL AS auth_users_exists
            """)
            )
            .mappings()
            .one()
        )
    except Exception:
        raise IntegrationSafetyError(
            "Cannot establish the dedicated local PostgreSQL instance identity."
        ) from None

    _validate_identity(identity, target)


def verify_integration_lock(connection: Connection) -> None:
    """Fail closed if the session advisory lock is no longer held."""
    try:
        held = connection.execute(
            text("""SELECT EXISTS (
                SELECT 1 FROM pg_locks
                WHERE locktype = 'advisory'
                  AND pid = pg_backend_pid()
                  AND classid = 0 AND objid = 420042 AND objsubid = 1
            )""")
        ).scalar_one()
        connection.rollback()
    except Exception:
        raise IntegrationSafetyError(
            "Integration lock connection was lost; stop before further writes."
        ) from None
    if not held:
        raise IntegrationSafetyError(
            "Integration advisory lock is no longer held; stop before further writes."
        )


def alembic_config_for_connection(connection: Connection) -> Any:
    """Build Alembic configuration with the guarded connection injected."""
    from alembic.config import Config

    api_root = Path(__file__).resolve().parents[2]
    config = Config(str(api_root / "alembic.ini"))
    config.attributes["connection"] = connection
    return config


def run_alembic(
    connection: Connection,
    target: IntegrationTarget,
    operation: Any,
    *,
    destructive: bool = False,
) -> Any:
    """Run one Alembic operation on an identity-checked, transaction-clean connection.

    Alembic receives the connection explicitly and owns its migration transaction.
    The caller must supply a fresh connection; unrelated caller transactions are
    rejected instead of being rolled back here.
    """
    if destructive and not _is_enabled(os.environ.get(ALLOW_DESTRUCTIVE_ENV)):
        raise IntegrationSafetyError(
            f"Set {ALLOW_DESTRUCTIVE_ENV}=1 for destructive Alembic operations."
        )
    if connection.in_transaction():
        raise IntegrationSafetyError(
            "Alembic requires a fresh connection without a caller-owned transaction."
        )
    verify_integration_database(connection, target)
    # The SELECT above autobegins a SQLAlchemy transaction. End only this
    # helper-owned, read-only identity check before handing control to Alembic.
    connection.rollback()
    if connection.in_transaction():
        raise IntegrationSafetyError("Identity verification transaction did not end.")
    try:
        result = operation(alembic_config_for_connection(connection))
    except BaseException:
        if connection.in_transaction():
            connection.rollback()
        raise
    # Alembic commits migrations itself. Read-only commands can leave the
    # connection autobegun, so clean that transaction before returning.
    if connection.in_transaction():
        connection.rollback()
    return result


def restore_expected_revision(
    current_revision: Any,
    verify_identity: Any,
    upgrade_head: Any,
    verify_final_state: Any,
) -> None:
    """Perform one guarded recovery attempt and verify its resulting state."""
    verify_identity()
    revision = current_revision()
    if revision != "0002_user_profiles":
        upgrade_head()
    verify_identity()
    verify_final_state()


def run_cleanup_preserving_failure(cleanup: Any) -> None:
    """Run targeted cleanup without masking a test exception already in flight."""
    primary = sys.exc_info()[1]
    try:
        cleanup()
    except Exception as cleanup_error:
        report = f"Targeted integration cleanup failed: {cleanup_error}"
        if primary is not None:
            primary.add_note(report)
            return
        raise RuntimeError(report) from cleanup_error


def require_permission_denied(error: Any) -> None:
    """Accept only PostgreSQL insufficient-privilege SQLSTATE 42501."""
    original = getattr(error, "orig", None)
    sqlstate = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
    if sqlstate != "42501":
        raise error
