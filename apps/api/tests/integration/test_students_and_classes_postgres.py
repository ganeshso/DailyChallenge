"""Real PostgreSQL behavior checks for DC-44 student/class persistence."""

import time
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from alembic import command
from tests.integration_support.database import (
    IntegrationTarget,
    require_permission_denied,
    run_alembic,
    run_cleanup_preserving_failure,
    verify_integration_lock,
)

pytestmark = pytest.mark.integration


def assert_rejected(session: Session, statement: str, parameters: dict) -> None:
    """Require a database error while preserving the enclosing transaction."""
    try:
        with session.begin_nested():
            session.execute(text(statement), parameters)
            raise AssertionError("PostgreSQL accepted an operation that must fail.")
    except DBAPIError:
        return


def test_dc44_migration_persists_and_alembic_check_is_clean(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_target: IntegrationTarget,
    integration_lock,
) -> None:
    """The ordinary fixture upgrades to the current head and matches metadata."""
    assert (
        MigrationContext.configure(
            integration_session.connection()
        ).get_current_revision()
        == "0023_final_group_explanation_handoff"
    )
    grades = set(
        integration_session.execute(
            text("SELECT grade_level FROM academic_classes")
        ).scalars()
    )
    assert {3, 4, 5} <= grades

    verify_integration_lock(integration_lock)
    with migrated_integration_engine.connect() as connection:
        run_alembic(
            connection,
            integration_target,
            lambda config: command.check(config),
        )


def test_class_and_student_constraints_and_profile_lifecycle(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    """Catalog, optional profile, class references, and lifecycle rules hold."""
    class_id = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3")
    ).scalar_one()

    # A student without a login is valid, and generated defaults are present.
    student_id = integration_session.execute(
        text("""
            INSERT INTO students (display_name, academic_class_id)
            VALUES ('No Login Student', :class_id) RETURNING id
        """),
        {"class_id": class_id},
    ).scalar_one()
    student = integration_session.execute(
        text("""
            SELECT user_profile_id, status, created_at, updated_at
            FROM students WHERE id=:id
        """),
        {"id": student_id},
    ).one()
    assert student.user_profile_id is None
    assert student.status == "active"
    assert student.created_at is not None and student.updated_at is not None

    # Grades 1 and 12 are in range; out of range and duplicate values are rejected.
    for grade in (0, 13, 3):
        assert_rejected(
            integration_session,
            "INSERT INTO academic_classes (grade_level) VALUES (:grade)",
            {"grade": grade},
        )
    for grade in (1, 12):
        integration_session.execute(
            text("INSERT INTO academic_classes (grade_level) VALUES (:grade)"),
            {"grade": grade},
        )

    # Profile associations are optional but unique when supplied.
    linked_student_id = integration_session.execute(
        text("""
            INSERT INTO students (display_name, academic_class_id, user_profile_id)
            VALUES ('Linked Student', :class_id, :profile_id) RETURNING id
        """),
        {"class_id": class_id, "profile_id": profile_identity},
    ).scalar_one()
    assert_rejected(
        integration_session,
        """
        INSERT INTO students (display_name, academic_class_id, user_profile_id)
        VALUES ('Duplicate Link', :class_id, :profile_id)
        """,
        {"class_id": class_id, "profile_id": profile_identity},
    )
    assert_rejected(
        integration_session,
        """
        INSERT INTO students (display_name, academic_class_id)
        VALUES ('Bad class', :id)
        """,
        {"id": uuid4()},
    )

    # Database checks bound names and allowed statuses for both models.
    for name in ("", "   ", "x" * 121):
        assert_rejected(
            integration_session,
            """
            INSERT INTO students (display_name, academic_class_id)
            VALUES (:name, :id)
            """,
            {"name": name, "id": class_id},
        )
    assert_rejected(
        integration_session,
        "INSERT INTO students (display_name, academic_class_id, status) "
        "VALUES ('Bad status', :id, 'pending')",
        {"id": class_id},
    )
    assert_rejected(
        integration_session,
        "INSERT INTO academic_classes (grade_level, status) VALUES (6, 'pending')",
        {},
    )

    # Removing the profile preserves the student; referenced classes are protected.
    integration_session.execute(
        text("DELETE FROM user_profiles WHERE id=:id"), {"id": profile_identity}
    )
    assert (
        integration_session.execute(
            text("SELECT user_profile_id FROM students WHERE id=:id"),
            {"id": linked_student_id},
        ).scalar_one()
        is None
    )
    assert_rejected(
        integration_session,
        "DELETE FROM academic_classes WHERE id=:id",
        {"id": class_id},
    )


def test_audit_triggers_advance_and_protect_identity(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_lock,
) -> None:
    """Both audit triggers advance timestamps and preserve immutable columns."""
    identity = uuid4()
    student_id = uuid4()
    class_id = None
    try:
        verify_integration_lock(integration_lock)
        with migrated_integration_engine.begin() as connection:
            # Keep audit updates off the migration-seeded grade catalog rows.
            class_id = connection.execute(
                text(
                    "INSERT INTO academic_classes (grade_level) VALUES (6) RETURNING id"
                )
            ).scalar_one()
            connection.execute(
                text("""
                    INSERT INTO auth.users
                        (id,aud,role,email,raw_app_meta_data,raw_user_meta_data,
                         created_at,updated_at,is_anonymous)
                    VALUES (:id,'authenticated','authenticated',:email,
                            CAST('{}' AS jsonb),CAST('{}' AS jsonb),now(),now(),false)
                """),
                {"id": identity, "email": f"dc-student-{identity}@example.test"},
            )
            connection.execute(
                text("""
                    INSERT INTO user_profiles (id,display_name)
                    VALUES (:id,'Audit Profile')
                """),
                {"id": identity},
            )
            connection.execute(
                text("""
                    INSERT INTO students
                        (id,display_name,academic_class_id,user_profile_id)
                    VALUES (:id,'Before',:class_id,:profile_id)
                """),
                {"id": student_id, "class_id": class_id, "profile_id": identity},
            )

        with migrated_integration_engine.connect() as connection:
            before = connection.execute(
                text("""
                    SELECT s.created_at AS student_created,
                           s.updated_at AS student_updated,
                           c.created_at AS class_created, c.updated_at AS class_updated,
                           c.id AS class_id
                    FROM students s JOIN academic_classes c ON c.id=s.academic_class_id
                    WHERE s.id=:id
                """),
                {"id": student_id},
            ).one()
        time.sleep(0.02)
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text("UPDATE students SET display_name='After' WHERE id=:id"),
                {"id": student_id},
            )
            connection.execute(
                text(
                    """
                    UPDATE academic_classes SET description='Audit update'
                    WHERE id=:id
                    """
                ),
                {"id": before.class_id},
            )
        with migrated_integration_engine.connect() as connection:
            after = connection.execute(
                text("""
                    SELECT s.created_at AS student_created,
                           s.updated_at AS student_updated,
                           c.created_at AS class_created, c.updated_at AS class_updated
                    FROM students s JOIN academic_classes c ON c.id=s.academic_class_id
                    WHERE s.id=:id
                """),
                {"id": student_id},
            ).one()
        assert after.student_created == before.student_created
        assert after.student_updated > before.student_updated
        assert after.class_created == before.class_created
        assert after.class_updated > before.class_updated

        for table, row_id in (
            ("students", student_id),
            ("academic_classes", before.class_id),
        ):
            assert_rejected(
                integration_session,
                f"UPDATE {table} SET id=:new_id WHERE id=:id",
                {"id": row_id, "new_id": uuid4()},
            )
            assert_rejected(
                integration_session,
                f"""
                UPDATE {table} SET created_at=created_at - interval '1 day'
                WHERE id=:id
                """,
                {"id": row_id},
            )
    finally:

        def cleanup() -> None:
            verify_integration_lock(integration_lock)
            with migrated_integration_engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM students WHERE id=:id"), {"id": student_id}
                )
                connection.execute(
                    text("DELETE FROM auth.users WHERE id=:id"), {"id": identity}
                )
                if class_id is not None:
                    connection.execute(
                        text("DELETE FROM academic_classes WHERE id=:id"),
                        {"id": class_id},
                    )

        run_cleanup_preserving_failure(cleanup)


def test_roster_index_rls_and_browser_role_denial(
    integration_session: Session,
) -> None:
    """The roster index exists and browser roles have no direct table access."""
    index_def = integration_session.execute(
        text("""
            SELECT indexdef FROM pg_indexes
            WHERE schemaname='public' AND indexname='ix_students_academic_class_status'
        """)
    ).scalar_one()
    assert "(academic_class_id, status)" in index_def

    for table in ("academic_classes", "students"):
        state = integration_session.execute(
            text("""
                SELECT relrowsecurity, relforcerowsecurity
                FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='public' AND c.relname=:table
            """),
            {"table": table},
        ).one()
        assert state.relrowsecurity is True
        assert state.relforcerowsecurity is False
        assert (
            integration_session.execute(
                text(
                    """
                    SELECT count(*) FROM pg_policies
                    WHERE schemaname='public' AND tablename=:table
                    """
                ),
                {"table": table},
            ).scalar_one()
            == 0
        )
        for role in ("anon", "authenticated"):
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                assert not integration_session.execute(
                    text("SELECT has_table_privilege(:role,:table,:privilege)"),
                    {"role": role, "table": f"public.{table}", "privilege": privilege},
                ).scalar_one()
            connection = integration_session.connection()
            connection.exec_driver_sql(f"SET LOCAL ROLE {role}")
            try:
                try:
                    with integration_session.begin_nested():
                        integration_session.execute(
                            text(f"SELECT * FROM public.{table} LIMIT 0")
                        )
                        raise AssertionError(f"{role} unexpectedly read {table}.")
                except DBAPIError as error:
                    require_permission_denied(error)
            finally:
                connection.exec_driver_sql("RESET ROLE")
