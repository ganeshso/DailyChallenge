"""Guarded PostgreSQL schema and lifecycle checks for DC-60 mappings."""

from uuid import UUID

import pytest
from alembic.migration import MigrationContext
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from tests.integration_support.database import (
    IntegrationTarget,
    run_alembic,
    verify_integration_lock,
)

pytestmark = pytest.mark.integration


def test_telegram_mapping_migration_security_and_metadata_are_current(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_target: IntegrationTarget,
    integration_lock,
) -> None:
    assert (
        MigrationContext.configure(
            integration_session.connection()
        ).get_current_revision()
        == "0011_telegram_group_mappings"
    )
    protected = integration_session.scalar(
        text(
            "SELECT relrowsecurity FROM pg_class "
            "WHERE oid='public.telegram_group_mappings'::regclass"
        )
    )
    assert protected is True
    grants = integration_session.execute(
        text(
            "SELECT has_table_privilege('anon', "
            "'public.telegram_group_mappings','SELECT'), "
            "has_table_privilege('anon', "
            "'public.telegram_group_mappings','INSERT'), "
            "has_table_privilege('authenticated', "
            "'public.telegram_group_mappings','SELECT'), "
            "has_table_privilege('authenticated','public.telegram_group_mappings','INSERT')"
        )
    ).one()
    assert tuple(grants) == (False, False, False, False)
    verify_integration_lock(integration_lock)
    with migrated_integration_engine.connect() as connection:
        run_alembic(
            connection, integration_target, lambda config: command.check(config)
        )


def test_telegram_mapping_constraints_bigint_and_audit_trigger(
    integration_session: Session, profile_identity: UUID
) -> None:
    group_id = integration_session.scalar(
        text(
            "INSERT INTO learning_groups (name, owner_user_profile_id) "
            "VALUES ('DC-60 Group', :owner) RETURNING id"
        ),
        {"owner": profile_identity},
    )
    mapping_id = integration_session.scalar(
        text("""
        INSERT INTO telegram_group_mappings
            (learning_group_id, telegram_chat_id, registered_by_user_profile_id)
        VALUES (:group, -9223372036854775807, :owner) RETURNING id
    """),
        {"group": group_id, "owner": profile_identity},
    )
    assert (
        integration_session.scalar(
            text("SELECT telegram_chat_id FROM telegram_group_mappings WHERE id=:id"),
            {"id": mapping_id},
        )
        == -9223372036854775807
    )
    before = integration_session.scalar(
        text("SELECT updated_at FROM telegram_group_mappings WHERE id=:id"),
        {"id": mapping_id},
    )
    integration_session.execute(
        text(
            "UPDATE telegram_group_mappings "
            "SET registration_status='inactive' WHERE id=:id"
        ),
        {"id": mapping_id},
    )
    after = integration_session.scalar(
        text("SELECT updated_at FROM telegram_group_mappings WHERE id=:id"),
        {"id": mapping_id},
    )
    assert after >= before
    with pytest.raises(IntegrityError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "UPDATE telegram_group_mappings "
                    "SET registration_status='invalid' WHERE id=:id"
                ),
                {"id": mapping_id},
            )
    with pytest.raises(IntegrityError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "INSERT INTO telegram_group_mappings "
                    "(learning_group_id, telegram_chat_id, "
                    "registered_by_user_profile_id) "
                    "VALUES (:group, 42, :owner)"
                ),
                {"group": group_id, "owner": profile_identity},
            )
    with pytest.raises(IntegrityError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "INSERT INTO telegram_group_mappings "
                    "(learning_group_id, telegram_chat_id, "
                    "registered_by_user_profile_id) "
                    "VALUES (:group, -9223372036854775807, :owner)"
                ),
                {"group": group_id, "owner": profile_identity},
            )
