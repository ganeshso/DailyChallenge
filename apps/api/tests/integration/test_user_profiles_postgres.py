"""Real PostgreSQL behavior tests for DC-42 profile and role constraints."""

import time
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.integration_support.database import (
    run_cleanup_preserving_failure,
    verify_integration_lock,
)

pytestmark = pytest.mark.integration


def assert_rejected(session: Session, statement: str, parameters: dict) -> None:
    """Require a database error while keeping the outer test transaction usable."""
    try:
        with session.begin_nested():
            session.execute(text(statement), parameters)
            raise AssertionError("PostgreSQL accepted an operation that must fail.")
    except DBAPIError:
        return


def test_valid_profile_defaults_to_active_without_roles(
    integration_session: Session, auth_identity: UUID
) -> None:
    integration_session.execute(
        text("INSERT INTO user_profiles (id, display_name) VALUES (:id, 'Ada')"),
        {"id": auth_identity},
    )
    row = integration_session.execute(
        text("SELECT account_status FROM user_profiles WHERE id=:id"),
        {"id": auth_identity},
    ).one()
    roles = integration_session.execute(
        text("SELECT count(*) FROM user_profile_roles WHERE profile_id=:id"),
        {"id": auth_identity},
    ).scalar_one()
    assert row.account_status == "active"
    assert roles == 0


@pytest.mark.parametrize(
    ("statement", "parameters"),
    [
        (
            "INSERT INTO user_profiles (id, display_name) VALUES (:id, 'Unknown')",
            {"id": uuid4()},
        ),
        (
            "INSERT INTO user_profiles (id, display_name) VALUES (:id, '')",
            {"id": None},
        ),
        (
            "INSERT INTO user_profiles (id, display_name) VALUES (:id, '   ')",
            {"id": None},
        ),
        (
            "INSERT INTO user_profiles (id, display_name, account_status) "
            "VALUES (:id, 'Bad status', 'pending')",
            {"id": None},
        ),
    ],
)
def test_profile_database_rejects_invalid_rows(
    integration_session: Session,
    auth_identity: UUID,
    statement: str,
    parameters: dict,
) -> None:
    parameters = {**parameters, "id": parameters.get("id") or auth_identity}
    assert_rejected(integration_session, statement, parameters)


def test_duplicate_profile_is_rejected(
    integration_session: Session, profile_identity: UUID
) -> None:
    assert_rejected(
        integration_session,
        "INSERT INTO user_profiles (id, display_name) VALUES (:id, 'Duplicate')",
        {"id": profile_identity},
    )


def test_roles_allow_admin_and_teacher_and_reject_invalid_assignments(
    integration_session: Session, profile_identity: UUID
) -> None:
    for role in ("admin", "teacher"):
        integration_session.execute(
            text(
                "INSERT INTO user_profile_roles (profile_id, role) VALUES (:id, :role)"
            ),
            {"id": profile_identity, "role": role},
        )
    assert (
        integration_session.execute(
            text("SELECT count(*) FROM user_profile_roles WHERE profile_id=:id"),
            {"id": profile_identity},
        ).scalar_one()
        == 2
    )
    assert_rejected(
        integration_session,
        "INSERT INTO user_profile_roles (profile_id, role) VALUES (:id, 'admin')",
        {"id": profile_identity},
    )
    assert_rejected(
        integration_session,
        "INSERT INTO user_profile_roles (profile_id, role) VALUES (:id, 'student')",
        {"id": profile_identity},
    )
    assert_rejected(
        integration_session,
        "INSERT INTO user_profile_roles (profile_id, role) VALUES (:id, 'teacher')",
        {"id": uuid4()},
    )


def test_profile_delete_cascades_to_roles(
    integration_session: Session, profile_identity: UUID
) -> None:
    integration_session.execute(
        text("INSERT INTO user_profile_roles (profile_id, role) VALUES (:id, 'admin')"),
        {"id": profile_identity},
    )
    integration_session.execute(
        text("DELETE FROM user_profiles WHERE id=:id"), {"id": profile_identity}
    )
    assert (
        integration_session.execute(
            text("SELECT count(*) FROM user_profile_roles WHERE profile_id=:id"),
            {"id": profile_identity},
        ).scalar_one()
        == 0
    )


def test_auth_delete_cascades_to_profile_and_roles(
    integration_session: Session, profile_identity: UUID
) -> None:
    integration_session.execute(
        text(
            "INSERT INTO user_profile_roles (profile_id, role) VALUES (:id, 'teacher')"
        ),
        {"id": profile_identity},
    )
    integration_session.execute(
        text("DELETE FROM auth.users WHERE id=:id"), {"id": profile_identity}
    )
    assert (
        integration_session.execute(
            text("SELECT count(*) FROM user_profiles WHERE id=:id"),
            {"id": profile_identity},
        ).scalar_one()
        == 0
    )
    assert (
        integration_session.execute(
            text("SELECT count(*) FROM user_profile_roles WHERE profile_id=:id"),
            {"id": profile_identity},
        ).scalar_one()
        == 0
    )


def test_identity_and_creation_time_are_immutable(
    integration_session: Session, profile_identity: UUID
) -> None:
    assert_rejected(
        integration_session,
        "UPDATE user_profiles SET id=:new_id WHERE id=:id",
        {"id": profile_identity, "new_id": uuid4()},
    )
    assert_rejected(
        integration_session,
        "UPDATE user_profiles SET created_at=created_at - interval '1 day' "
        "WHERE id=:id",
        {"id": profile_identity},
    )


def test_update_trigger_advances_updated_at_in_separate_transactions(
    migrated_integration_engine: Engine, integration_lock
) -> None:
    identity = uuid4()
    email = f"dc-integration-{identity}@example.test"
    try:
        verify_integration_lock(integration_lock)
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO auth.users
                    (id,aud,role,email,raw_app_meta_data,raw_user_meta_data,
                     created_at,updated_at,is_anonymous)
                    VALUES (:id,'authenticated','authenticated',:email,
                            CAST('{}' AS jsonb),CAST('{}' AS jsonb),now(),now(),
                            false)"""),
                {"id": identity, "email": email},
            )
            connection.execute(
                text(
                    "INSERT INTO user_profiles (id,display_name) VALUES (:id,'Before')"
                ),
                {"id": identity},
            )
        time.sleep(0.01)
        verify_integration_lock(integration_lock)
        with migrated_integration_engine.begin() as connection:
            before = connection.execute(
                text("SELECT created_at,updated_at FROM user_profiles WHERE id=:id"),
                {"id": identity},
            ).one()
            connection.execute(
                text("UPDATE user_profiles SET display_name='After' WHERE id=:id"),
                {"id": identity},
            )
        with migrated_integration_engine.connect() as connection:
            after = connection.execute(
                text("SELECT created_at,updated_at FROM user_profiles WHERE id=:id"),
                {"id": identity},
            ).one()
        assert after.created_at == before.created_at
        assert after.updated_at > before.updated_at
    finally:

        def cleanup() -> None:
            verify_integration_lock(integration_lock)
            with migrated_integration_engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM auth.users WHERE id=:id"), {"id": identity}
                )

        run_cleanup_preserving_failure(cleanup)
