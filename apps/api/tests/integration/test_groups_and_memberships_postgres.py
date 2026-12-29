"""Guarded PostgreSQL checks for DC-46 group persistence."""

import time
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from alembic import command
from app.modules.classes.schemas import AcademicClassUpdate
from app.modules.classes.services import update_class
from app.modules.groups import repository as group_repository
from app.modules.groups.schemas import LearningGroupCreate, LearningGroupUpdate
from app.modules.groups.services import (
    add_member,
    create_group,
    remove_member,
    update_group,
)
from app.modules.students.schemas import StudentUpdate
from app.modules.students.services import update_student
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile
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


def add_group_and_student(
    session: Session, profile_id: UUID
) -> tuple[UUID, UUID, UUID]:
    """Create synthetic group and student rows within the rollback fixture."""
    class_id = session.execute(
        text("INSERT INTO academic_classes (grade_level) VALUES (6) RETURNING id")
    ).scalar_one()
    student_id = session.execute(
        text("""
            INSERT INTO students (display_name, academic_class_id)
            VALUES ('DC-46 Student', :class_id) RETURNING id
        """),
        {"class_id": class_id},
    ).scalar_one()
    group_id = session.execute(
        text("""
            INSERT INTO learning_groups (name, owner_user_profile_id, academic_class_id)
            VALUES ('DC-46 Group', :owner, :class_id) RETURNING id
        """),
        {"owner": profile_id, "class_id": class_id},
    ).scalar_one()
    return group_id, student_id, class_id


def test_dc46_migration_persists_and_alembic_check_is_clean(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_target: IntegrationTarget,
    integration_lock,
) -> None:
    """The current schema includes group persistence and matches PostgreSQL."""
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


def test_group_and_membership_constraints_and_restrictive_deletes(
    integration_session: Session, profile_identity: UUID
) -> None:
    """FKs, membership lifecycle checks, rejoin history, and RESTRICT hold."""
    class_id = integration_session.execute(
        text("INSERT INTO academic_classes (grade_level) VALUES (6) RETURNING id")
    ).scalar_one()
    group_id = integration_session.execute(
        text("""
            INSERT INTO learning_groups (name, owner_user_profile_id)
            VALUES ('No Class Group', :owner) RETURNING id
        """),
        {"owner": profile_identity},
    ).scalar_one()
    class_group_id = integration_session.execute(
        text("""
            INSERT INTO learning_groups (name, owner_user_profile_id, academic_class_id)
            VALUES ('Class Group', :owner, :class_id) RETURNING id
        """),
        {"owner": profile_identity, "class_id": class_id},
    ).scalar_one()
    assert (
        integration_session.execute(
            text("SELECT academic_class_id FROM learning_groups WHERE id=:id"),
            {"id": group_id},
        ).scalar_one()
        is None
    )

    # Owner, class, group, and student references are checked by PostgreSQL.
    for column, value in (("academic_class_id", uuid4()),):
        assert_rejected(
            integration_session,
            f"INSERT INTO learning_groups (name, owner_user_profile_id, {column}) "
            f"VALUES ('Bad FK', :owner, :value)",
            {"owner": profile_identity, "value": value},
        )
    assert_rejected(
        integration_session,
        "INSERT INTO learning_groups (name, owner_user_profile_id) "
        "VALUES ('Bad owner', :owner)",
        {"owner": uuid4()},
    )
    student_id = integration_session.execute(
        text("""
            INSERT INTO students (display_name, academic_class_id)
            VALUES ('DC-46 Member', :class_id) RETURNING id
        """),
        {"class_id": class_id},
    ).scalar_one()
    assert_rejected(
        integration_session,
        "INSERT INTO group_memberships (learning_group_id, student_id) "
        "VALUES (:group_id, :student_id)",
        {"group_id": uuid4(), "student_id": student_id},
    )
    assert_rejected(
        integration_session,
        "INSERT INTO group_memberships (learning_group_id, student_id) "
        "VALUES (:group_id, :student_id)",
        {"group_id": group_id, "student_id": uuid4()},
    )
    first_id = integration_session.execute(
        text("""
            INSERT INTO group_memberships (learning_group_id, student_id)
            VALUES (:group_id, :student_id) RETURNING id
        """),
        {"group_id": class_group_id, "student_id": student_id},
    ).scalar_one()
    assert_rejected(
        integration_session,
        "INSERT INTO group_memberships (learning_group_id, student_id) "
        "VALUES (:group_id, :student_id)",
        {"group_id": class_group_id, "student_id": student_id},
    )
    integration_session.execute(
        text("""
            UPDATE group_memberships
            SET status='inactive', deactivated_at=now()
            WHERE id=:id
        """),
        {"id": first_id},
    )
    second_id = integration_session.execute(
        text("""
            INSERT INTO group_memberships (learning_group_id, student_id)
            VALUES (:group_id, :student_id) RETURNING id
        """),
        {"group_id": class_group_id, "student_id": student_id},
    ).scalar_one()
    assert second_id != first_id

    for status, deactivated_at in (("active", "now()"), ("inactive", "NULL")):
        assert_rejected(
            integration_session,
            "INSERT INTO group_memberships "
            "(learning_group_id, student_id, status, deactivated_at) "
            f"VALUES (:group_id, :student_id, '{status}', {deactivated_at})",
            {"group_id": group_id, "student_id": student_id},
        )
    assert_rejected(
        integration_session,
        "INSERT INTO group_memberships "
        "(learning_group_id, student_id, status, joined_at, deactivated_at) "
        "VALUES (:group_id, :student_id, 'inactive', now(), now() - interval '1 day')",
        {"group_id": group_id, "student_id": student_id},
    )
    assert_rejected(
        integration_session,
        "DELETE FROM learning_groups WHERE id=:id",
        {"id": class_group_id},
    )
    assert_rejected(
        integration_session,
        "DELETE FROM students WHERE id=:id",
        {"id": student_id},
    )
    assert_rejected(
        integration_session,
        "DELETE FROM academic_classes WHERE id=:id",
        {"id": class_id},
    )
    assert_rejected(
        integration_session,
        "DELETE FROM user_profiles WHERE id=:id",
        {"id": profile_identity},
    )


def test_group_audit_triggers_updates_and_preserve_immutable_fields(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_lock,
    profile_identity: UUID,
) -> None:
    """Updates work; timestamps advance and identity fields stay immutable."""
    group_id, student_id, class_id = add_group_and_student(
        integration_session, profile_identity
    )
    membership_id = integration_session.execute(
        text("""
            INSERT INTO group_memberships (learning_group_id, student_id)
            VALUES (:group_id, :student_id) RETURNING id
        """),
        {"group_id": group_id, "student_id": student_id},
    ).scalar_one()

    # PostgreSQL now() is transaction-stable. Commit synthetic rows and perform
    # each audit update in its own transaction, then remove only these IDs.
    integration_session.commit()
    try:
        with migrated_integration_engine.connect() as connection:
            before = connection.execute(
                text("""
                    SELECT g.id AS group_id, g.created_at AS group_created,
                           g.updated_at AS group_updated,
                           m.id AS membership_id, m.created_at AS membership_created,
                           m.updated_at AS membership_updated, m.joined_at
                    FROM learning_groups g
                    JOIN group_memberships m ON m.learning_group_id=g.id
                    WHERE g.id=:group_id AND m.id=:membership_id
                """),
                {"group_id": group_id, "membership_id": membership_id},
            ).one()
        time.sleep(0.02)
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text("UPDATE learning_groups SET name='Group after' WHERE id=:id"),
                {"id": group_id},
            )
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE group_memberships SET status='inactive', "
                    "deactivated_at=now() WHERE id=:id"
                ),
                {"id": membership_id},
            )
        with migrated_integration_engine.connect() as connection:
            after = connection.execute(
                text("""
                    SELECT g.created_at AS group_created, g.updated_at AS group_updated,
                           m.created_at AS membership_created,
                           m.updated_at AS membership_updated, m.joined_at
                    FROM learning_groups g
                    JOIN group_memberships m ON m.learning_group_id=g.id
                    WHERE g.id=:group_id AND m.id=:membership_id
                """),
                {"group_id": group_id, "membership_id": membership_id},
            ).one()
        assert after.group_created == before.group_created
        assert after.group_updated > before.group_updated
        assert after.membership_created == before.membership_created
        assert after.membership_updated > before.membership_updated
        assert after.joined_at == before.joined_at

        for table, row_id in (
            ("learning_groups", group_id),
            ("group_memberships", membership_id),
        ):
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
        assert_rejected(
            integration_session,
            "UPDATE group_memberships SET joined_at=joined_at - interval '1 day' "
            "WHERE id=:id",
            {"id": membership_id},
        )
    finally:
        integration_session.rollback()

        def cleanup() -> None:
            verify_integration_lock(integration_lock)
            with migrated_integration_engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM group_memberships WHERE learning_group_id=:id"),
                    {"id": group_id},
                )
                connection.execute(
                    text("DELETE FROM learning_groups WHERE id=:id"), {"id": group_id}
                )
                connection.execute(
                    text("DELETE FROM students WHERE id=:id"), {"id": student_id}
                )
                connection.execute(
                    text("DELETE FROM academic_classes WHERE id=:id"),
                    {"id": class_id},
                )
                connection.execute(
                    text("DELETE FROM user_profiles WHERE id=:id"),
                    {"id": profile_identity},
                )
                connection.execute(
                    text("DELETE FROM auth.users WHERE id=:id"),
                    {"id": profile_identity},
                )

        run_cleanup_preserving_failure(cleanup)


def test_group_partial_indexes_rls_and_browser_role_denial(
    integration_session: Session,
) -> None:
    """Partial indexes exist and browser roles cannot access either table."""
    expected_indexes = {
        "ix_learning_groups_owner_status": ("owner_user_profile_id, status", None),
        "ix_learning_groups_academic_class_not_null": (
            "academic_class_id",
            "academic_class_id IS NOT NULL",
        ),
        "uq_group_memberships_active_group_student": (
            "learning_group_id, student_id",
            "status = 'active'",
        ),
        "ix_group_memberships_active_student": ("student_id", "status = 'active'"),
    }
    for name, (columns, predicate) in expected_indexes.items():
        index_def = integration_session.execute(
            text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE schemaname='public' AND indexname=:name"
            ),
            {"name": name},
        ).scalar_one()
        assert columns in index_def
        if predicate:
            assert predicate in index_def

    for table in ("learning_groups", "group_memberships"):
        state = integration_session.execute(
            text("""
                SELECT relrowsecurity, relforcerowsecurity FROM pg_class c
                JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='public' AND c.relname=:table
            """),
            {"table": table},
        ).one()
        assert state.relrowsecurity is True
        assert state.relforcerowsecurity is False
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


def test_dc47_services_preserve_history_and_block_invalidating_updates(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_lock,
    profile_identity: UUID,
) -> None:
    """Real service writes preserve leave/rejoin history and eligibility rules."""
    class_id = integration_session.execute(
        text("INSERT INTO academic_classes (grade_level) VALUES (7) RETURNING id")
    ).scalar_one()
    student_id = integration_session.execute(
        text("""
            INSERT INTO students (display_name, academic_class_id)
            VALUES ('DC-47 Student', :class_id) RETURNING id
        """),
        {"class_id": class_id},
    ).scalar_one()
    current = ActiveUserProfile(
        profile=UserProfile(id=profile_identity, display_name="DC-47 Owner"),
        roles=frozenset({ApplicationRole.TEACHER}),
    )
    group = create_group(
        integration_session,
        current,
        LearningGroupCreate(name="DC-47 Group", academic_class_id=class_id),
    )
    try:
        first = add_member(integration_session, current, group.id, student_id)
        removed = remove_member(integration_session, current, group.id, student_id)
        second = add_member(integration_session, current, group.id, student_id)

        assert removed.status == "inactive"
        assert removed.deactivated_at is not None
        assert second.membership_id != first.membership_id
        rows = integration_session.execute(
            text("""
                SELECT id, status, deactivated_at FROM group_memberships
                WHERE learning_group_id=:group_id AND student_id=:student_id
                ORDER BY joined_at, id
            """),
            {"group_id": group.id, "student_id": student_id},
        ).all()
        assert len(rows) == 2
        assert rows[0].status == "inactive" and rows[0].deactivated_at is not None
        assert rows[1].status == "active" and rows[1].deactivated_at is None

        for operation in (
            lambda: update_group(
                integration_session,
                current,
                group.id,
                LearningGroupUpdate(status="inactive"),
            ),
            lambda: update_student(
                integration_session,
                student_id,
                StudentUpdate(status="inactive"),
            ),
            lambda: update_class(
                integration_session,
                class_id,
                AcademicClassUpdate(status="inactive"),
            ),
        ):
            with pytest.raises(Exception) as error:
                operation()
            assert getattr(error.value, "status_code", None) == 409
    finally:
        integration_session.rollback()

        def cleanup() -> None:
            verify_integration_lock(integration_lock)
            with migrated_integration_engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM group_memberships WHERE learning_group_id=:id"),
                    {"id": group.id},
                )
                connection.execute(
                    text("DELETE FROM learning_groups WHERE id=:id"), {"id": group.id}
                )
                connection.execute(
                    text("DELETE FROM students WHERE id=:id"), {"id": student_id}
                )
                connection.execute(
                    text("DELETE FROM academic_classes WHERE id=:id"),
                    {"id": class_id},
                )
                connection.execute(
                    text("DELETE FROM user_profiles WHERE id=:id"),
                    {"id": profile_identity},
                )
                connection.execute(
                    text("DELETE FROM auth.users WHERE id=:id"),
                    {"id": profile_identity},
                )

        run_cleanup_preserving_failure(cleanup)


def test_locked_group_query_refreshes_previously_loaded_attributes(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_lock,
    profile_identity: UUID,
) -> None:
    """A locking read replaces stale identity-map state after waiting."""
    current = ActiveUserProfile(
        profile=UserProfile(id=profile_identity, display_name="DC-47 Owner"),
        roles=frozenset({ApplicationRole.TEACHER}),
    )
    group = create_group(
        integration_session, current, LearningGroupCreate(name="Lock refresh group")
    )
    try:
        loaded = group_repository.get_group(integration_session, group.id)
        assert loaded is not None and loaded.status == "active"
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text("UPDATE learning_groups SET status='inactive' WHERE id=:id"),
                {"id": group.id},
            )

        locked = group_repository.get_group(
            integration_session, group.id, for_update=True
        )

        assert locked is loaded
        assert locked is not None and locked.status == "inactive"
    finally:
        integration_session.rollback()

        def cleanup() -> None:
            verify_integration_lock(integration_lock)
            with migrated_integration_engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM learning_groups WHERE id=:id"), {"id": group.id}
                )
                connection.execute(
                    text("DELETE FROM user_profiles WHERE id=:id"),
                    {"id": profile_identity},
                )
                connection.execute(
                    text("DELETE FROM auth.users WHERE id=:id"),
                    {"id": profile_identity},
                )

        run_cleanup_preserving_failure(cleanup)


def test_membership_removal_timestamp_is_after_transaction_start(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_lock,
    profile_identity: UUID,
) -> None:
    """Removal time is evaluated after membership locks, not with transaction now()."""
    class_id = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3")
    ).scalar_one()
    student_id = integration_session.execute(
        text("""
            INSERT INTO students (display_name, academic_class_id)
            VALUES ('DC-47 Removal Clock', :class_id) RETURNING id
        """),
        {"class_id": class_id},
    ).scalar_one()
    current = ActiveUserProfile(
        profile=UserProfile(id=profile_identity, display_name="DC-47 Owner"),
        roles=frozenset({ApplicationRole.TEACHER}),
    )
    group = create_group(
        integration_session, current, LearningGroupCreate(name="Removal clock group")
    )
    try:
        membership = add_member(integration_session, current, group.id, student_id)
        transaction_started_at = integration_session.execute(
            text("SELECT transaction_timestamp()")
        ).scalar_one()
        time.sleep(0.05)

        removed = remove_member(integration_session, current, group.id, student_id)

        assert removed.membership_id == membership.membership_id
        assert removed.deactivated_at is not None
        assert removed.deactivated_at > transaction_started_at
    finally:
        integration_session.rollback()

        def cleanup() -> None:
            verify_integration_lock(integration_lock)
            with migrated_integration_engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM group_memberships WHERE learning_group_id=:id"),
                    {"id": group.id},
                )
                connection.execute(
                    text("DELETE FROM learning_groups WHERE id=:id"), {"id": group.id}
                )
                connection.execute(
                    text("DELETE FROM students WHERE id=:id"), {"id": student_id}
                )
                connection.execute(
                    text("DELETE FROM user_profiles WHERE id=:id"),
                    {"id": profile_identity},
                )
                connection.execute(
                    text("DELETE FROM auth.users WHERE id=:id"),
                    {"id": profile_identity},
                )

        run_cleanup_preserving_failure(cleanup)
