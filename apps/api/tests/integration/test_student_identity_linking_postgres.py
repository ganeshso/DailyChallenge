"""Guarded PostgreSQL coverage for DC-66 identity storage and invariants."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

pytestmark = pytest.mark.integration


def _student(session: Session, class_id: UUID) -> UUID:
    return session.scalar(
        text(
            "INSERT INTO students (display_name, academic_class_id) "
            "VALUES ('Synthetic identity test', :class_id) RETURNING id"
        ),
        {"class_id": class_id},
    )


def test_identity_tables_are_private_and_reassignment_is_blocked(
    integration_session: Session, profile_identity: UUID
) -> None:
    class_id = integration_session.scalar(
        text("INSERT INTO academic_classes (grade_level) VALUES (6) RETURNING id")
    )
    first_student = _student(integration_session, class_id)
    second_student = _student(integration_session, class_id)
    identity_id = uuid4()
    account = f"dc-test-account-{uuid4().hex}"
    provider_user_id = str(8_000_000_000 + uuid4().int % 900_000_000)
    integration_session.execute(
        text(
            "INSERT INTO student_external_identities "
            "(id, student_id, provider, provider_account_id, provider_user_id, "
            "status, verified_at) VALUES (:id, :student_id, 'telegram', :account, "
            ":provider_user_id, 'active', clock_timestamp())"
        ),
        {
            "id": identity_id,
            "student_id": first_student,
            "account": account,
            "provider_user_id": provider_user_id,
        },
    )

    with pytest.raises(DBAPIError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "INSERT INTO student_external_identities "
                    "(student_id, provider, provider_account_id, provider_user_id, "
                    "status, verified_at) VALUES (:student_id, 'telegram', :account, "
                    ":provider_user_id, 'active', clock_timestamp())"
                ),
                {
                    "student_id": second_student,
                    "account": account,
                    "provider_user_id": provider_user_id,
                },
            )

    for table in ("student_external_identities", "student_identity_link_requests"):
        assert (
            integration_session.scalar(
                text(
                    "SELECT relrowsecurity FROM pg_class WHERE oid=to_regclass(:table)"
                ),
                {"table": f"public.{table}"},
            )
            is True
        )
        assert (
            integration_session.scalar(
                text("SELECT has_table_privilege('authenticated', :table, 'SELECT')"),
                {"table": f"public.{table}"},
            )
            is False
        )
        assert (
            integration_session.scalar(
                text("SELECT has_table_privilege('anon', :table, 'SELECT')"),
                {"table": f"public.{table}"},
            )
            is False
        )

    assert (
        integration_session.scalar(
            text("SELECT count(*) FROM student_external_identities WHERE id=:id"),
            {"id": identity_id},
        )
        == 1
    )

    integration_session.execute(
        text(
            "UPDATE student_external_identities SET status='revoked', "
            "revoked_at=clock_timestamp(), revoked_by_user_profile_id=:admin "
            "WHERE id=:id"
        ),
        {"admin": profile_identity, "id": identity_id},
    )
    with pytest.raises(DBAPIError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "UPDATE student_external_identities SET status='active', "
                    "revoked_at=NULL, revoked_by_user_profile_id=NULL WHERE id=:id"
                ),
                {"id": identity_id},
            )

    digest = b"D" * 32
    integration_session.execute(
        text(
            "INSERT INTO student_identity_link_requests "
            "(student_id, provider, provider_account_id, credential_digest, "
            "credential_key_version, issued_by_user_profile_id, expires_at) "
            "VALUES (:student_id, 'telegram', :account, :digest, 'test-v1', "
            ":admin, clock_timestamp() + interval '15 minutes')"
        ),
        {
            "student_id": first_student,
            "account": account,
            "digest": digest,
            "admin": profile_identity,
        },
    )
    request_id = integration_session.scalar(
        text(
            "SELECT id FROM student_identity_link_requests "
            "WHERE credential_digest=:digest"
        ),
        {"digest": digest},
    )
    integration_session.execute(
        text(
            "UPDATE student_identity_link_requests SET status='revoked', "
            "revoked_at=clock_timestamp(), revoked_by_user_profile_id=:admin "
            "WHERE id=:id"
        ),
        {"admin": profile_identity, "id": request_id},
    )
    with pytest.raises(DBAPIError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "UPDATE student_identity_link_requests SET status='pending', "
                    "revoked_at=NULL, revoked_by_user_profile_id=NULL WHERE id=:id"
                ),
                {"id": request_id},
            )
