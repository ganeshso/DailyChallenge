"""Guarded PostgreSQL schema and lifecycle checks for DC-60 mappings."""

from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from fastapi import HTTPException
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.modules.telegram_groups import services
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile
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
        == "0023_final_group_explanation_handoff"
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


@pytest.mark.parametrize(
    ("delivery_status", "last_error"),
    [
        ("pending", None),
        ("processing", None),
        ("failed", "unknown_delivery_outcome"),
    ],
)
@pytest.mark.parametrize("operation", ["change", "deactivate"])
def test_unresolved_publication_blocks_mapping_change_and_deactivation(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
    delivery_status: str,
    last_error: str | None,
    operation: str,
) -> None:
    group_id = _create_mapping_guard_fixture(
        integration_session,
        profile_identity,
        delivery_status=delivery_status,
        last_error=last_error,
        mapping_chat_id=-60001,
    )
    current = _administrator(profile_identity)
    monkeypatch.setattr(services, "_verify_destination", lambda *_: None)

    with Session(
        bind=integration_session.connection(),
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    ) as service_session:
        with pytest.raises(HTTPException) as error:
            if operation == "change":
                services.save_mapping(service_session, current, group_id, -60002)
            else:
                services.deactivate_mapping(service_session, current, group_id)
        assert error.value.status_code == 409

    row = integration_session.execute(
        text(
            "SELECT telegram_chat_id, registration_status "
            "FROM telegram_group_mappings WHERE learning_group_id=:group"
        ),
        {"group": group_id},
    ).one()
    assert tuple(row) == (-60001, "active")


def test_mapping_registration_succeeds_without_outstanding_publication(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    group_id = _create_mapping_guard_fixture(integration_session, profile_identity)
    monkeypatch.setattr(services, "_verify_destination", lambda *_: None)

    with Session(
        bind=integration_session.connection(),
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    ) as service_session:
        mapping = services.save_mapping(
            service_session, _administrator(profile_identity), group_id, -60003
        )

    assert mapping.telegram_chat_id == -60003
    assert mapping.registration_status == "active"


def test_sent_publication_does_not_block_mapping_change(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    group_id = _create_mapping_guard_fixture(
        integration_session,
        profile_identity,
        delivery_status="sent",
        mapping_chat_id=-60004,
    )
    monkeypatch.setattr(services, "_verify_destination", lambda *_: None)

    with Session(
        bind=integration_session.connection(),
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    ) as service_session:
        mapping = services.save_mapping(
            service_session, _administrator(profile_identity), group_id, -60005
        )

    assert mapping.telegram_chat_id == -60005
    assert mapping.registration_status == "active"


def _administrator(profile_id: UUID) -> ActiveUserProfile:
    return ActiveUserProfile(
        profile=UserProfile(id=profile_id, display_name="DC-60 Admin"),
        roles=frozenset({ApplicationRole.ADMIN}),
    )


def _create_mapping_guard_fixture(
    session: Session,
    profile_id: UUID,
    *,
    delivery_status: str | None = None,
    last_error: str | None = None,
    mapping_chat_id: int | None = None,
) -> UUID:
    token = uuid4()
    class_id = session.scalar(
        text(
            "SELECT id FROM academic_classes "
            "WHERE grade_level=3 AND status='active' LIMIT 1"
        )
    )
    subject_id = session.scalar(
        text("INSERT INTO subjects(name) VALUES (:name) RETURNING id"),
        {"name": f"DC-60 subject {token}"},
    )
    topic_id = session.scalar(
        text(
            "INSERT INTO topics(subject_id,name) VALUES (:subject,:name) RETURNING id"
        ),
        {"subject": subject_id, "name": f"DC-60 topic {token}"},
    )
    question_id = session.scalar(
        text(
            "INSERT INTO questions(topic_id,academic_class_id,question_text,"
            "difficulty) "
            "VALUES (:topic,:class,:prompt,'easy') RETURNING id"
        ),
        {
            "topic": topic_id,
            "class": class_id,
            "prompt": f"DC-60 prompt {token}",
        },
    )
    group_id = session.scalar(
        text(
            "INSERT INTO learning_groups(name,owner_user_profile_id,academic_class_id) "
            "VALUES (:name,:owner,:class) RETURNING id"
        ),
        {"name": f"DC-60 group {token}", "owner": profile_id, "class": class_id},
    )
    challenge_id = session.scalar(
        text(
            "INSERT INTO challenges(learning_group_id,question_id,"
            "created_by_user_profile_id,challenge_date,time_zone,closes_at) "
            "VALUES (:group,:question,:owner,current_date,'UTC',"
            "now()+interval '1 day') "
            "RETURNING id"
        ),
        {"group": group_id, "question": question_id, "owner": profile_id},
    )
    if mapping_chat_id is not None:
        session.execute(
            text(
                "INSERT INTO telegram_group_mappings "
                "(learning_group_id,telegram_chat_id,registered_by_user_profile_id) "
                "VALUES (:group,:chat,:owner)"
            ),
            {"group": group_id, "chat": mapping_chat_id, "owner": profile_id},
        )
    if delivery_status is not None:
        session.execute(
            text(
                "INSERT INTO message_outbox "
                "(challenge_id,event_type,idempotency_key,payload,delivery_status,"
                "claimed_at,sent_at,provider_reference,last_error) "
                "VALUES (:challenge,'challenge_published',:key,'{}'::jsonb,:status,"
                "CASE WHEN :status='processing' THEN now() END,"
                "CASE WHEN :status='sent' THEN now() END,"
                "CASE WHEN :status='sent' THEN 'synthetic-reference' END,:error)"
            ),
            {
                "challenge": challenge_id,
                "key": f"dc60-publication-{challenge_id}",
                "status": delivery_status,
                "error": last_error,
            },
        )
    return group_id
