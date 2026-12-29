"""Guarded PostgreSQL checks for DC-48 subject and topic persistence."""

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
    """Require a PostgreSQL constraint error without aborting the outer txn."""
    try:
        with session.begin_nested():
            session.execute(text(statement), parameters)
            raise AssertionError("PostgreSQL accepted an operation that must fail.")
    except DBAPIError:
        return


def synthetic_subject(session: Session, name: str) -> UUID:
    return session.execute(
        text("INSERT INTO subjects (name) VALUES (:name) RETURNING id"),
        {"name": name},
    ).scalar_one()


def test_dc48_migration_and_deterministic_catalog_seed(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_target: IntegrationTarget,
    integration_lock,
) -> None:
    """Revision 0005 persists exact catalog seed and no schema drift remains."""
    assert (
        MigrationContext.configure(
            integration_session.connection()
        ).get_current_revision()
        == "0023_final_group_explanation_handoff"
    )
    verify_integration_lock(integration_lock)
    with migrated_integration_engine.connect() as connection:
        run_alembic(
            connection, integration_target, lambda config: command.check(config)
        )
        catalog = connection.execute(
            text("""
                SELECT s.name AS subject_name, t.name AS topic_name,
                       t.display_order,
                       array_agg(c.grade_level ORDER BY c.grade_level) AS grades
                FROM subjects s
                JOIN topics t ON t.subject_id=s.id
                JOIN topic_academic_classes ta ON ta.topic_id=t.id
                JOIN academic_classes c ON c.id=ta.academic_class_id
                WHERE lower(s.name)=lower('Mathematics')
                GROUP BY s.name, t.name, t.display_order
                ORDER BY t.display_order
            """)
        ).all()
        assert [row.topic_name for row in catalog] == [
            "Division",
            "Fractions",
            "Measurement",
            "Time",
            "Money",
        ]
        assert [row.display_order for row in catalog] == [1, 2, 3, 4, 5]
        assert all(row.subject_name == "Mathematics" for row in catalog)
        assert all(row.grades == [3, 4, 5] for row in catalog)
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM subjects "
                    "WHERE lower(name)=lower('Mathematics')"
                )
            ).scalar_one()
            == 1
        )


def test_subject_topic_constraints_and_grade_associations(
    integration_session: Session,
) -> None:
    """Case-insensitive keys, checks, FKs, association uniqueness and RESTRICT hold."""
    subject_id = synthetic_subject(integration_session, f"DC-48 {uuid4()}")
    other_subject_id = synthetic_subject(integration_session, f"DC-48 Other {uuid4()}")
    topic_id = integration_session.execute(
        text(
            "INSERT INTO topics (subject_id, name) "
            "VALUES (:subject, 'Same') RETURNING id"
        ),
        {"subject": subject_id},
    ).scalar_one()
    other_topic_id = integration_session.execute(
        text(
            "INSERT INTO topics (subject_id, name) "
            "VALUES (:subject, 'Same') RETURNING id"
        ),
        {"subject": other_subject_id},
    ).scalar_one()
    assert topic_id != other_topic_id

    assert_rejected(
        integration_session,
        "INSERT INTO subjects (name) VALUES (:name)",
        {
            "name": integration_session.execute(
                text("SELECT name FROM subjects WHERE id=:id"), {"id": subject_id}
            )
            .scalar_one()
            .upper()
        },
    )
    for statement, params in (
        ("INSERT INTO subjects (name) VALUES ('   ')", {}),
        ("INSERT INTO subjects (name, status) VALUES ('Bad status', 'paused')", {}),
        (
            "INSERT INTO topics (subject_id, name) VALUES (:id, '   ')",
            {"id": subject_id},
        ),
        (
            "INSERT INTO topics (subject_id, name, status) "
            "VALUES (:id, 'Bad status', 'paused')",
            {"id": subject_id},
        ),
        (
            "INSERT INTO topics (subject_id, name, display_order) "
            "VALUES (:id, 'Bad order', -1)",
            {"id": subject_id},
        ),
        (
            "INSERT INTO topics (subject_id, name) VALUES (:id, 'Bad subject FK')",
            {"id": uuid4()},
        ),
    ):
        assert_rejected(integration_session, statement, params)
    assert_rejected(
        integration_session,
        "INSERT INTO topics (subject_id, name) VALUES (:id, 'same')",
        {"id": subject_id},
    )

    class_id = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3")
    ).scalar_one()
    integration_session.execute(
        text(
            "INSERT INTO topic_academic_classes (topic_id, academic_class_id) "
            "VALUES (:t, :c)"
        ),
        {"t": topic_id, "c": class_id},
    )
    for topic, academic_class in ((uuid4(), class_id), (topic_id, uuid4())):
        assert_rejected(
            integration_session,
            "INSERT INTO topic_academic_classes (topic_id, academic_class_id) "
            "VALUES (:t, :c)",
            {"t": topic, "c": academic_class},
        )
    assert_rejected(
        integration_session,
        "INSERT INTO topic_academic_classes (topic_id, academic_class_id) "
        "VALUES (:t, :c)",
        {"t": topic_id, "c": class_id},
    )
    assert_rejected(
        integration_session,
        "DELETE FROM topics WHERE id=:id",
        {"id": topic_id},
    )
    assert_rejected(
        integration_session,
        "DELETE FROM subjects WHERE id=:id",
        {"id": subject_id},
    )


def test_subject_topic_audit_immutability_rls_and_browser_permissions(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_lock,
) -> None:
    """Audit triggers protect IDs/creation times and browser roles have no access."""
    subject_id = synthetic_subject(integration_session, f"DC-48 Audit {uuid4()}")
    topic_id = integration_session.execute(
        text(
            "INSERT INTO topics (subject_id, name) VALUES (:id, 'Audit') RETURNING id"
        ),
        {"id": subject_id},
    ).scalar_one()
    integration_session.commit()
    try:
        with migrated_integration_engine.connect() as connection:
            before = connection.execute(
                text("SELECT created_at, updated_at FROM subjects WHERE id=:id"),
                {"id": subject_id},
            ).one()
        time.sleep(0.02)
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text("UPDATE subjects SET description='updated' WHERE id=:id"),
                {"id": subject_id},
            )
        with migrated_integration_engine.connect() as connection:
            after = connection.execute(
                text("SELECT created_at, updated_at FROM subjects WHERE id=:id"),
                {"id": subject_id},
            ).one()
        assert after.created_at == before.created_at
        assert after.updated_at > before.updated_at
        for table, row_id in (("subjects", subject_id), ("topics", topic_id)):
            assert_rejected(
                integration_session,
                f"UPDATE {table} SET id=:new_id WHERE id=:id",
                {"id": row_id, "new_id": uuid4()},
            )
            assert_rejected(
                integration_session,
                f"UPDATE {table} SET created_at=created_at - interval '1 day' "
                "WHERE id=:id",
                {"id": row_id},
            )
        for table in ("subjects", "topics", "topic_academic_classes"):
            state = integration_session.execute(
                text("""
                    SELECT c.relrowsecurity FROM pg_class c
                    JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='public' AND c.relname=:table
                """),
                {"table": table},
            ).scalar_one()
            assert state is True
            assert (
                integration_session.execute(
                    text(
                        "SELECT count(*) FROM pg_policies "
                        "WHERE schemaname='public' AND tablename=:table"
                    ),
                    {"table": table},
                ).scalar_one()
                == 0
            )
            for role in ("anon", "authenticated"):
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                    assert not integration_session.execute(
                        text("SELECT has_table_privilege(:role,:table,:privilege)"),
                        {
                            "role": role,
                            "table": f"public.{table}",
                            "privilege": privilege,
                        },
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
    finally:
        integration_session.rollback()

        def cleanup() -> None:
            verify_integration_lock(integration_lock)
            with migrated_integration_engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM topic_academic_classes WHERE topic_id=:id"),
                    {"id": topic_id},
                )
                connection.execute(
                    text("DELETE FROM topics WHERE subject_id=:id"), {"id": subject_id}
                )
                connection.execute(
                    text("DELETE FROM subjects WHERE id=:id"), {"id": subject_id}
                )

        run_cleanup_preserving_failure(cleanup)
