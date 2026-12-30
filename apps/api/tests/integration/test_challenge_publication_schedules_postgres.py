"""Guarded PostgreSQL schema and access checks for DC-86 schedules."""

from datetime import UTC, datetime, timedelta
from json import dumps
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import Session

from alembic import command
from app.modules.challenges import scheduling, services
from app.modules.challenges.models import Challenge
from app.modules.challenges.schedule_models import (
    ChallengeScheduleAuthorizationEvent,
)
from tests.integration_support.database import (
    IntegrationTarget,
    require_permission_denied,
    run_alembic,
    verify_integration_lock,
)

pytestmark = pytest.mark.integration


def _draft_challenge(session: Session, owner: UUID) -> UUID:
    token = uuid4().hex
    class_id = session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3 AND status='active'")
    ).scalar_one()
    subject_id = session.execute(
        text("INSERT INTO subjects(name) VALUES (:name) RETURNING id"),
        {"name": f"DC-86 subject {token}"},
    ).scalar_one()
    topic_id = session.execute(
        text(
            "INSERT INTO topics(subject_id,name) VALUES (:subject,:name) RETURNING id"
        ),
        {"subject": subject_id, "name": f"DC-86 topic {token}"},
    ).scalar_one()
    session.execute(
        text(
            "INSERT INTO topic_academic_classes(topic_id,academic_class_id) "
            "VALUES (:topic,:class)"
        ),
        {"topic": topic_id, "class": class_id},
    )
    question_id = session.execute(
        text(
            "INSERT INTO questions(topic_id,academic_class_id,question_text,"
            "difficulty,status) VALUES (:topic,:class,'DC-86 prompt','easy','draft') "
            "RETURNING id"
        ),
        {"topic": topic_id, "class": class_id},
    ).scalar_one()
    session.execute(
        text(
            "INSERT INTO question_options(question_id,option_text,display_order,"
            "is_correct) "
            "VALUES (:question,'Correct',1,true),(:question,'Other',2,false)"
        ),
        {"question": question_id},
    )
    session.execute(
        text("UPDATE questions SET status='in_review' WHERE id=:id"),
        {"id": question_id},
    )
    session.execute(
        text("UPDATE questions SET status='published' WHERE id=:id"),
        {"id": question_id},
    )
    group_id = session.execute(
        text(
            "INSERT INTO learning_groups(name,owner_user_profile_id) "
            "VALUES (:name,:owner) RETURNING id"
        ),
        {"name": f"DC-86 schedule {token}", "owner": owner},
    ).scalar_one()
    return session.execute(
        text(
            "INSERT INTO challenges(learning_group_id,question_id,"
            "created_by_user_profile_id,challenge_date,time_zone,closes_at) "
            "SELECT :group,:question,:creator,"
            "(now() AT TIME ZONE 'Asia/Kolkata')::date,'Asia/Kolkata',"
            "(((now() AT TIME ZONE 'Asia/Kolkata')::date)::timestamp "
            "+ time '23:00') AT TIME ZONE 'Asia/Kolkata' "
            "RETURNING id"
        ),
        {"group": group_id, "question": question_id, "creator": owner},
    ).scalar_one()


def _add_due_schedule(
    session: Session, owner: UUID, *, add_mapping: bool = True
) -> UUID:
    session.execute(
        text(
            "INSERT INTO user_profile_roles(profile_id,role) VALUES (:profile,'admin')"
        ),
        {"profile": owner},
    )
    challenge_id = _draft_challenge(session, owner)
    challenge = session.get(Challenge, challenge_id)
    now = datetime.now(UTC)
    student_id = session.execute(
        text(
            "INSERT INTO students(display_name,academic_class_id) "
            "SELECT 'DC-86 synthetic',q.academic_class_id FROM questions q "
            "JOIN challenges c ON c.question_id=q.id WHERE c.id=:challenge "
            "RETURNING id"
        ),
        {"challenge": challenge_id},
    ).scalar_one()
    session.execute(
        text(
            "INSERT INTO group_memberships(learning_group_id,student_id) "
            "SELECT learning_group_id,:student FROM challenges WHERE id=:challenge"
        ),
        {"challenge": challenge_id, "student": student_id},
    )
    if add_mapping:
        session.execute(
            text(
                "INSERT INTO telegram_group_mappings(learning_group_id,"
                "telegram_chat_id,registered_by_user_profile_id) "
                "SELECT learning_group_id,-10012345,:admin FROM challenges "
                "WHERE id=:challenge"
            ),
            {"challenge": challenge_id, "admin": owner},
        )
    session.execute(
        text(
            "INSERT INTO challenge_publication_schedules("
            "challenge_id,scheduled_for,local_publication_time,time_zone,status,"
            "version,approved_version,approved_resource_snapshot,"
            "approved_by_user_profile_id,approved_at) VALUES ("
            ":challenge,:due,time '17:00','Asia/Kolkata','scheduled',1,1,"
            "CAST(:snapshot AS jsonb),:approver,:approved_at)"
        ),
        {
            "challenge": challenge_id,
            "due": now - timedelta(minutes=1),
            "snapshot": dumps(services._publication_resource_snapshot(challenge)),
            "approver": owner,
            "approved_at": now,
        },
    )
    session.add(
        ChallengeScheduleAuthorizationEvent(
            challenge_id=challenge_id,
            schedule_version=1,
            action="schedule_approved",
            actor_user_profile_id=owner,
            approved_resource_snapshot=services._publication_resource_snapshot(
                challenge
            ),
        )
    )
    session.flush()
    return challenge_id


def _service_session(integration_session: Session) -> Session:
    return Session(
        bind=integration_session.connection(),
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )


def test_due_publication_holds_when_approved_mapping_is_missing(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge_id = _add_due_schedule(
        integration_session, profile_identity, add_mapping=False
    )
    with _service_session(integration_session) as service_session:
        summary = scheduling.publish_due_schedules(service_session)

    assert summary.scanned == 1
    assert summary.published == 0
    assert summary.held == 1
    assert (
        integration_session.execute(
            text("SELECT status FROM challenges WHERE id=:id"), {"id": challenge_id}
        ).scalar_one()
        == "draft"
    )
    assert (
        integration_session.execute(
            text(
                "SELECT status FROM challenge_publication_schedules "
                "WHERE challenge_id=:id"
            ),
            {"id": challenge_id},
        ).scalar_one()
        == "scheduled"
    )


def test_due_publication_atomically_consumes_schedule_and_is_idempotent(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge_id = _add_due_schedule(integration_session, profile_identity)
    monkeypatch.setattr(scheduling, "_verify_destination", lambda *args: None)
    with _service_session(integration_session) as service_session:
        summary = scheduling.publish_due_schedules(service_session)
        repeated = scheduling.publish_due_schedules(service_session)

    assert summary.scanned == 1
    assert summary.published == 1
    assert summary.failed == 0
    assert repeated.scanned == 0
    assert (
        integration_session.execute(
            text("SELECT status FROM challenges WHERE id=:id"), {"id": challenge_id}
        ).scalar_one()
        == "published"
    )
    assert (
        integration_session.execute(
            text(
                "SELECT status FROM challenge_publication_schedules "
                "WHERE challenge_id=:id"
            ),
            {"id": challenge_id},
        ).scalar_one()
        == "published"
    )
    assert (
        integration_session.execute(
            text("SELECT count(*) FROM challenge_participants WHERE challenge_id=:id"),
            {"id": challenge_id},
        ).scalar_one()
        == 1
    )
    assert (
        integration_session.execute(
            text(
                "SELECT count(*) FROM message_outbox "
                "WHERE challenge_id=:id AND event_type='challenge_published'"
            ),
            {"id": challenge_id},
        ).scalar_one()
        == 1
    )


def test_due_publication_rolls_back_schedule_snapshot_and_outbox_together(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge_id = _add_due_schedule(integration_session, profile_identity)
    monkeypatch.setattr(scheduling, "_verify_destination", lambda *args: None)

    def fail_outbox(*args, **kwargs):
        raise SQLAlchemyError("synthetic outbox write failure")

    monkeypatch.setattr(services.outbox_repository, "add_event", fail_outbox)
    with _service_session(integration_session) as service_session:
        summary = scheduling.publish_due_schedules(service_session)

    assert summary.scanned == 1
    assert summary.published == 0
    assert summary.failed == 1
    assert (
        integration_session.execute(
            text("SELECT status FROM challenges WHERE id=:id"), {"id": challenge_id}
        ).scalar_one()
        == "draft"
    )
    assert (
        integration_session.execute(
            text(
                "SELECT status FROM challenge_publication_schedules "
                "WHERE challenge_id=:id"
            ),
            {"id": challenge_id},
        ).scalar_one()
        == "scheduled"
    )
    assert (
        integration_session.execute(
            text("SELECT count(*) FROM challenge_participants WHERE challenge_id=:id"),
            {"id": challenge_id},
        ).scalar_one()
        == 0
    )
    assert (
        integration_session.execute(
            text("SELECT count(*) FROM message_outbox WHERE challenge_id=:id"),
            {"id": challenge_id},
        ).scalar_one()
        == 0
    )


def test_dc86_schedule_migration_rls_and_metadata_are_current(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_target: IntegrationTarget,
    integration_lock,
) -> None:
    assert (
        MigrationContext.configure(
            integration_session.connection()
        ).get_current_revision()
        == "0027_schedule_auth_audit"
    )
    for table in (
        "challenge_publication_schedules",
        "challenge_schedule_authorization_events",
    ):
        protected = integration_session.execute(
            text(
                "SELECT relrowsecurity FROM pg_class WHERE oid=cast(:table AS regclass)"
            ),
            {"table": f"public.{table}"},
        ).scalar_one()
        assert protected is True
        privileges = integration_session.execute(
            text(
                "SELECT has_table_privilege('anon',:table,'SELECT'),"
                "has_table_privilege('anon',:table,'INSERT'),"
                "has_table_privilege('authenticated',:table,'SELECT'),"
                "has_table_privilege('authenticated',:table,'INSERT')"
            ),
            {"table": f"public.{table}"},
        ).one()
        assert tuple(privileges) == (False, False, False, False)
    verify_integration_lock(integration_lock)
    with migrated_integration_engine.connect() as connection:
        run_alembic(
            connection, integration_target, lambda config: command.check(config)
        )


def test_schedule_unique_challenge_state_and_grant_provenance_constraints(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge_id = _draft_challenge(integration_session, profile_identity)
    schedule_id = integration_session.execute(
        text(
            "INSERT INTO challenge_publication_schedules("
            "challenge_id,scheduled_for,local_publication_time,time_zone,"
            "approved_resource_snapshot,approved_by_user_profile_id,approved_at) "
            "VALUES (:challenge,now()+interval '1 day',time '17:00',"
            "'Asia/Kolkata','{}'::jsonb,:approver,now()) RETURNING challenge_id"
        ),
        {"challenge": challenge_id, "approver": profile_identity},
    ).scalar_one()
    assert schedule_id == challenge_id
    assert integration_session.execute(
        text(
            "SELECT status,version,approved_version,missed_publication_grace_minutes "
            "FROM challenge_publication_schedules WHERE challenge_id=:id"
        ),
        {"id": schedule_id},
    ).one() == ("scheduled", 1, 1, 15)
    event_id = integration_session.execute(
        text(
            "INSERT INTO challenge_schedule_authorization_events("
            "challenge_id,schedule_version,action,actor_user_profile_id,"
            "approved_resource_snapshot) VALUES (:challenge,1,'schedule_approved',"
            ":actor,'{}'::jsonb) RETURNING id"
        ),
        {"challenge": challenge_id, "actor": profile_identity},
    ).scalar_one()
    try:
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "UPDATE challenge_schedule_authorization_events "
                    "SET action='automation_revoked' WHERE id=:id"
                ),
                {"id": event_id},
            )
    except DBAPIError as error:
        assert getattr(error.orig, "sqlstate", None) == "P0001"
        assert error.orig.diag.message_primary == (
            "Schedule authorization evidence is immutable"
        )
    else:
        raise AssertionError("Schedule authorization evidence was mutable")

    for statement, values, expected_constraint in (
        (
            "UPDATE challenge_publication_schedules SET status='invalid' "
            "WHERE challenge_id=:id",
            {"id": schedule_id},
            "ck_challenge_publication_schedules_status",
        ),
        (
            "UPDATE challenge_publication_schedules SET "
            "automation_authorized_at=now() WHERE challenge_id=:id",
            {"id": schedule_id},
            "ck_challenge_publication_schedules_grant_provenance",
        ),
        (
            "UPDATE challenge_publication_schedules SET approved_version=version+1 "
            "WHERE challenge_id=:id",
            {"id": schedule_id},
            "ck_challenge_publication_schedules_version",
        ),
    ):
        try:
            with integration_session.begin_nested():
                integration_session.execute(text(statement), values)
        except DBAPIError as error:
            assert getattr(error.orig, "sqlstate", None) == "23514"
            assert error.orig.diag.constraint_name == expected_constraint
        else:
            raise AssertionError("Schedule integrity constraint did not reject input")

    try:
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "INSERT INTO challenge_publication_schedules("
                    "challenge_id,scheduled_for,local_publication_time,time_zone,"
                    "approved_resource_snapshot,approved_by_user_profile_id,"
                    "approved_at) VALUES (:challenge,now(),time '17:00',"
                    "'Asia/Kolkata','{}',:approver,now())"
                ),
                {"challenge": challenge_id, "approver": profile_identity},
            )
    except DBAPIError as error:
        assert getattr(error.orig, "sqlstate", None) == "23505"
        assert error.orig.diag.constraint_name == "pk_challenge_publication_schedules"
    else:
        raise AssertionError("A second schedule for the challenge was accepted")


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_browser_roles_cannot_read_or_write_schedule_table(
    integration_session: Session, role: str, profile_identity: UUID
) -> None:
    connection = integration_session.connection()
    connection.exec_driver_sql(f"SET LOCAL ROLE {role}")
    try:
        for statement in (
            "SELECT challenge_id FROM public.challenge_publication_schedules LIMIT 0",
            "INSERT INTO public.challenge_publication_schedules("
            "challenge_id,scheduled_for,local_publication_time,time_zone,"
            "approved_resource_snapshot,approved_by_user_profile_id,approved_at) "
            f"VALUES ('{uuid4()}',now(),time '17:00','Asia/Kolkata','{{}}',"
            f"'{profile_identity}',now())",
            "UPDATE public.challenge_publication_schedules SET status='cancelled' "
            "WHERE false",
            "DELETE FROM public.challenge_publication_schedules WHERE false",
            "SELECT id FROM public.challenge_schedule_authorization_events LIMIT 0",
            "UPDATE public.challenge_schedule_authorization_events "
            "SET action='automation_revoked' WHERE false",
        ):
            try:
                with integration_session.begin_nested():
                    integration_session.execute(text(statement))
            except DBAPIError as error:
                require_permission_denied(error)
            else:
                raise AssertionError(f"{role} unexpectedly accessed schedules")
    finally:
        connection.exec_driver_sql("RESET ROLE")
