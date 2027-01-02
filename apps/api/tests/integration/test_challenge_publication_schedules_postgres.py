"""Guarded PostgreSQL schema and access checks for DC-86 schedules."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from json import dumps
from threading import Barrier, Event, get_ident
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.core.config import Settings
from app.modules.automation import run_once
from app.modules.challenges import scheduling, services
from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.challenges.schedule_models import (
    ChallengePublicationSchedule,
    ChallengeScheduleAuthorizationEvent,
)
from app.modules.challenges.schedule_schemas import PublicationScheduleCreate
from app.modules.messaging import dispatcher, inbound_repository
from app.modules.messaging.identity_models import StudentExternalIdentity
from app.modules.messaging.inbound_repository import persist_inbound_update
from app.modules.messaging.models import (
    ChallengeResponse,
    ChallengeResponseFinalization,
    MessageOutbox,
    ProviderPollAssociation,
    ProviderPollClosureEvidence,
)
from app.modules.messaging.telegram_client import (
    TelegramBotClient,
    TelegramHttpResponse,
)
from app.modules.messaging.telegram_webhook import normalize_telegram_update
from app.modules.scoring.models import (
    ChallengeScoreSettlement,
    PointTransaction,
    StudentBadge,
)
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile
from tests.integration.test_poll_answer_resolution_postgres import (
    _InboundFlowTelegramTransport,
)
from tests.integration_support.database import (
    IntegrationTarget,
    require_permission_denied,
    run_alembic,
    verify_integration_lock,
)

pytestmark = pytest.mark.integration


def _draft_challenge(
    session: Session, owner: UUID, *, explanation: str | None = None
) -> UUID:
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
    if explanation is not None:
        session.execute(
            text("UPDATE questions SET explanation=:explanation WHERE id=:question"),
            {"explanation": explanation, "question": question_id},
        )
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
            "(now() AT TIME ZONE 'Asia/Kolkata')::date,'UTC',"
            "((now() AT TIME ZONE 'UTC')::date + time '23:59') AT TIME ZONE 'UTC' "
            "RETURNING id"
        ),
        {"group": group_id, "question": question_id, "creator": owner},
    ).scalar_one()


def _add_due_schedule(
    session: Session,
    owner: UUID,
    *,
    add_mapping: bool = True,
    record_event: bool = True,
    service_approval: bool = False,
    extra_participants: int = 0,
    participation_policy: bool = False,
    explanation: str | None = None,
) -> UUID:
    session.execute(
        text(
            "INSERT INTO user_profile_roles(profile_id,role) "
            "VALUES (:profile,:role) ON CONFLICT DO NOTHING"
        ),
        {"profile": owner, "role": "teacher" if service_approval else "admin"},
    )
    mapping_admin_id = owner
    if service_approval:
        mapping_admin_id = uuid4()
        session.execute(
            text(
                "INSERT INTO auth.users(id,aud,role,email,raw_app_meta_data,"
                "raw_user_meta_data,created_at,updated_at,is_anonymous) VALUES "
                "(:id,'authenticated','authenticated',:email,'{}','{}',now(),now(),false)"
            ),
            {
                "id": mapping_admin_id,
                "email": f"dc89-mapping-admin-{mapping_admin_id}@example.test",
            },
        )
        session.add(
            UserProfile(id=mapping_admin_id, display_name="DC-89 mapping Admin")
        )
        session.flush()
        session.execute(
            text(
                "INSERT INTO user_profile_roles(profile_id,role) "
                "VALUES (:profile,'admin')"
            ),
            {"profile": mapping_admin_id},
        )
    challenge_id = _draft_challenge(session, owner, explanation=explanation)
    challenge = session.get(Challenge, challenge_id)
    if participation_policy:
        session.execute(
            text(
                "UPDATE challenges SET lifecycle_policy_version='participation-v1',"
                "poll_duration_minutes=240,answer_revision_minutes=5,"
                "participation_threshold_percent=50,"
                "participation_evaluation_delay_minutes=1,"
                "private_explanation_delay_minutes=1,"
                "early_completion_threshold_percent=100 WHERE id=:challenge"
            ),
            {"challenge": challenge_id},
        )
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
    for participant_number in range(extra_participants):
        extra_student_id = session.execute(
            text(
                "INSERT INTO students(display_name,academic_class_id) "
                "SELECT :display_name,q.academic_class_id FROM questions q "
                "JOIN challenges c ON c.question_id=q.id WHERE c.id=:challenge "
                "RETURNING id"
            ),
            {
                "display_name": f"DC-89 synthetic student {participant_number + 2}",
                "challenge": challenge_id,
            },
        ).scalar_one()
        session.execute(
            text(
                "INSERT INTO group_memberships(learning_group_id,student_id) "
                "SELECT learning_group_id,:student FROM challenges WHERE id=:challenge"
            ),
            {"challenge": challenge_id, "student": extra_student_id},
        )
    if add_mapping:
        chat_id = -int(uuid4().hex[:10], 16)
        session.execute(
            text(
                "INSERT INTO telegram_group_mappings(learning_group_id,"
                "telegram_chat_id,registered_by_user_profile_id) "
                "SELECT learning_group_id,:chat_id,:admin FROM challenges "
                "WHERE id=:challenge"
            ),
            {
                "challenge": challenge_id,
                "admin": mapping_admin_id,
                "chat_id": chat_id,
            },
        )
    if service_approval:
        current = ActiveUserProfile(
            profile=UserProfile(
                id=owner,
                display_name="DC-89 synthetic Teacher",
                account_status="active",
            ),
            roles=frozenset({ApplicationRole.TEACHER}),
        )
        with _service_session(session) as service_session:
            scheduling.create_schedule(
                service_session,
                current,
                challenge_id,
                PublicationScheduleCreate(authorize_automation=True),
            )
            service_session.execute(
                text(
                    "UPDATE challenge_publication_schedules "
                    "SET scheduled_for=clock_timestamp()-interval '1 minute' "
                    "WHERE challenge_id=:challenge"
                ),
                {"challenge": challenge_id},
            )
            service_session.commit()
    else:
        session.execute(
            text(
                "INSERT INTO challenge_publication_schedules("
                "challenge_id,scheduled_for,local_publication_time,time_zone,status,"
                "version,approved_version,approved_resource_snapshot,"
                "approved_by_user_profile_id,approved_at,"
                "automation_authorized_by_user_profile_id,automation_authorized_at,"
                "automation_authorized_version) VALUES ("
                ":challenge,:due,time '17:00','Asia/Kolkata','scheduled',1,1,"
                "CAST(:snapshot AS jsonb),:approver,:approved_at,"
                ":approver,:approved_at,1)"
            ),
            {
                "challenge": challenge_id,
                "due": now - timedelta(minutes=1),
                "snapshot": dumps(services._publication_resource_snapshot(challenge)),
                "approver": owner,
                "approved_at": now,
            },
        )
        if record_event:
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


def _create_committed_schedule_fixture(engine: Engine) -> tuple[UUID, UUID]:
    identity = uuid4()
    with Session(engine) as session:
        session.execute(
            text(
                "INSERT INTO auth.users(id,aud,role,email,raw_app_meta_data,"
                "raw_user_meta_data,created_at,updated_at,is_anonymous) VALUES "
                "(:id,'authenticated','authenticated',:email,'{}','{}',now(),now(),false)"
            ),
            {"id": identity, "email": f"dc86-race-{identity.hex}@example.test"},
        )
        session.execute(
            text(
                "INSERT INTO user_profiles(id,display_name) VALUES (:id,'DC-86 race')"
            ),
            {"id": identity},
        )
        challenge_id = _add_due_schedule(session, identity, record_event=False)
        session.commit()
    return identity, challenge_id


def _cleanup_committed_schedule_fixture(
    engine: Engine, identity: UUID, challenge_id: UUID
) -> None:
    """Retire committed fixtures because the database forbids challenge deletion."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE challenge_publication_schedules SET status='expired' "
                "WHERE challenge_id=:id "
                "AND status IN ('scheduled','paused','needs_reapproval')"
            ),
            {"id": challenge_id},
        )


def test_concurrent_manual_and_scheduled_publication_stage_once(
    migrated_integration_engine: Engine,
    integration_lock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity, challenge_id = _create_committed_schedule_fixture(
        migrated_integration_engine
    )
    monkeypatch.setattr(scheduling, "_verify_destination", lambda *args: None)
    current = ActiveUserProfile(
        profile=UserProfile(
            id=identity, display_name="DC-86 race", account_status="active"
        ),
        roles=frozenset({ApplicationRole.ADMIN}),
    )
    start = Barrier(2)

    def scheduled_publish() -> scheduling.PublicationPassSummary:
        with Session(migrated_integration_engine) as session:
            start.wait(timeout=5)
            return scheduling.publish_due_schedules(session)

    def manual_publish() -> object:
        with Session(migrated_integration_engine) as session:
            start.wait(timeout=5)
            return services.publish_challenge(session, current, challenge_id)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            scheduled = executor.submit(scheduled_publish)
            manual = executor.submit(manual_publish)
            scheduled_result = scheduled.result(timeout=15)
            assert manual.result(timeout=15).status == "published"
        with Session(migrated_integration_engine) as verify:
            assert (
                verify.execute(
                    text("SELECT status FROM challenges WHERE id=:id"),
                    {"id": challenge_id},
                ).scalar_one()
                == "published"
            )
            assert (
                verify.execute(
                    text(
                        "SELECT status FROM challenge_publication_schedules "
                        "WHERE challenge_id=:id"
                    ),
                    {"id": challenge_id},
                ).scalar_one()
                == "published"
            )
            assert (
                verify.execute(
                    text(
                        "SELECT count(*) FROM challenge_participants "
                        "WHERE challenge_id=:id"
                    ),
                    {"id": challenge_id},
                ).scalar_one()
                == 1
            )
            assert (
                verify.execute(
                    text("SELECT count(*) FROM message_outbox WHERE challenge_id=:id"),
                    {"id": challenge_id},
                ).scalar_one()
                == 1
            )
        assert scheduled_result.published in {0, 1}
    finally:
        _cleanup_committed_schedule_fixture(
            migrated_integration_engine, identity, challenge_id
        )


def test_publication_authorization_locks_precede_domain_locks_consistently(
    migrated_integration_engine: Engine,
    integration_lock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity, challenge_id = _create_committed_schedule_fixture(
        migrated_integration_engine
    )
    monkeypatch.setattr(scheduling, "_verify_destination", lambda *args: None)
    current = ActiveUserProfile(
        profile=UserProfile(
            id=identity, display_name="DC-86 lock order", account_status="active"
        ),
        roles=frozenset({ApplicationRole.ADMIN}),
    )
    scheduled_authorization_locked = Event()
    release_scheduled = Event()
    manual_authorization_attempted = Event()
    manual_group_locked = Event()
    manual_thread_id: int | None = None
    original_lock_authorizations = services._lock_publication_authorizations
    original_get_group = services.repository.get_group

    def observe_authorization_lock(session: Session, profile_ids: list[UUID]):
        nonlocal manual_thread_id
        if get_ident() == manual_thread_id:
            manual_authorization_attempted.set()
        result = original_lock_authorizations(session, profile_ids)
        if get_ident() != manual_thread_id:
            scheduled_authorization_locked.set()
            assert release_scheduled.wait(timeout=10)
        return result

    def observe_group_lock(session: Session, group_id: UUID, *, for_update=False):
        if for_update and get_ident() == manual_thread_id:
            manual_group_locked.set()
        return original_get_group(session, group_id, for_update=for_update)

    monkeypatch.setattr(
        services, "_lock_publication_authorizations", observe_authorization_lock
    )
    monkeypatch.setattr(services.repository, "get_group", observe_group_lock)

    def scheduled_publish() -> object:
        with Session(migrated_integration_engine) as session:
            return scheduling.publish_due_schedules(session)

    def manual_publish() -> object:
        nonlocal manual_thread_id
        manual_thread_id = get_ident()
        with Session(migrated_integration_engine) as session:
            return services.publish_challenge(session, current, challenge_id)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            scheduled = executor.submit(scheduled_publish)
            assert scheduled_authorization_locked.wait(timeout=10)
            manual = executor.submit(manual_publish)
            assert manual_authorization_attempted.wait(timeout=5)
            assert not manual_group_locked.wait(timeout=0.25)
            release_scheduled.set()
            assert scheduled.result(timeout=15).published == 1
            assert manual.result(timeout=15).status == "published"
    finally:
        release_scheduled.set()
        _cleanup_committed_schedule_fixture(
            migrated_integration_engine, identity, challenge_id
        )


def test_concurrent_group_reassignment_rejects_stale_teacher_ownership(
    migrated_integration_engine: Engine,
    integration_lock,
) -> None:
    identity, challenge_id = _create_committed_schedule_fixture(
        migrated_integration_engine
    )
    current = ActiveUserProfile(
        profile=UserProfile(
            id=identity, display_name="DC-86 Teacher", account_status="active"
        ),
        roles=frozenset({ApplicationRole.TEACHER}),
    )
    with migrated_integration_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM user_profile_roles WHERE profile_id=:id"),
            {"id": identity},
        )
        connection.execute(
            text(
                "INSERT INTO user_profile_roles(profile_id,role) VALUES (:id,'teacher')"
            ),
            {"id": identity},
        )
        moved_group_id = connection.execute(
            text(
                "INSERT INTO learning_groups(name,owner_user_profile_id) "
                "VALUES (:name,:owner) RETURNING id"
            ),
            {"name": f"DC-86 moved {uuid4().hex}", "owner": identity},
        ).scalar_one()

    group_locked = Event()
    reassignment_finished = Event()
    original_get_group = scheduling.repository.get_group

    def lock_original_group(session, group_id, *, for_update=False):
        group = original_get_group(session, group_id, for_update=for_update)
        if for_update:
            group_locked.set()
            assert reassignment_finished.wait(timeout=10)
        return group

    scheduling.repository.get_group = lock_original_group

    def reassign() -> None:
        assert group_locked.wait(timeout=10)
        try:
            with Session(migrated_integration_engine) as session:
                session.execute(
                    text("UPDATE challenges SET learning_group_id=:group WHERE id=:id"),
                    {"group": moved_group_id, "id": challenge_id},
                )
                session.commit()
        finally:
            reassignment_finished.set()

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            update = executor.submit(reassign)
            with Session(migrated_integration_engine) as session:
                with pytest.raises(HTTPException, match="Challenge changed"):
                    scheduling._locked_challenge_for_state(
                        session, current, challenge_id
                    )
            update.result(timeout=12)
    finally:
        scheduling.repository.get_group = original_get_group
        _cleanup_committed_schedule_fixture(
            migrated_integration_engine, identity, challenge_id
        )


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


def test_automation_runner_publishes_approved_schedule_and_associates_mock_poll(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise the scheduled challenge lifecycle through successive real passes."""
    monkeypatch.setattr(
        scheduling,
        "_scheduled_instant",
        lambda *_args: datetime.now(UTC) + timedelta(hours=1),
    )
    challenge_id = _add_due_schedule(
        integration_session,
        profile_identity,
        service_approval=True,
        extra_participants=1,
        participation_policy=True,
        explanation="A short synthetic explanation for the scheduled challenge.",
    )
    integration_session.execute(
        text(
            "UPDATE challenge_publication_schedules SET scheduled_for="
            "clock_timestamp() - interval '11 minutes' WHERE challenge_id=:challenge"
        ),
        {"challenge": challenge_id},
    )
    bot_id = 9_100_000_000 + uuid4().int % 899_999_999

    class LifecycleTelegramTransport(_InboundFlowTelegramTransport):
        def __init__(self, transport_bot_id: int) -> None:
            super().__init__(bot_id=transport_bot_id)
            self.closure_calls = 0

        def post_json(
            self,
            url: str,
            *,
            timeout_seconds: int,
            follow_redirects: bool,
            json_body: dict[str, object] | None = None,
        ) -> TelegramHttpResponse:
            if url.rsplit("/", 1)[-1] != "stopPoll":
                return super().post_json(
                    url,
                    timeout_seconds=timeout_seconds,
                    follow_redirects=follow_redirects,
                    json_body=json_body,
                )
            assert follow_redirects is False
            self.methods.append("stopPoll")
            self.bodies.append(json_body)
            self.closure_calls += 1
            return TelegramHttpResponse(
                status_code=200,
                headers={"Content-Type": "application/json"},
                body=dumps(
                    {
                        "ok": True,
                        "result": {
                            "id": self.poll_id,
                            "is_closed": True,
                        },
                    }
                ).encode(),
            )

    transport = LifecycleTelegramTransport(bot_id)
    publish_due_schedules = run_once.publish_due_schedules
    automation_event_ids = dispatcher._automation_event_ids
    publication_summaries = []
    publication_errors = []
    publish_scheduled_challenge = services.publish_scheduled_challenge
    real_datetime = services.datetime

    class DeterministicPublicationDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            current = real_datetime.now(tz)
            return current - timedelta(minutes=10)

    def publish_and_capture_error(*args, **kwargs):
        try:
            services.datetime = DeterministicPublicationDateTime
            return publish_scheduled_challenge(*args, **kwargs)
        except Exception as error:
            publication_errors.append(type(error).__name__)
            raise
        finally:
            services.datetime = real_datetime

    monkeypatch.setattr(
        services, "publish_scheduled_challenge", publish_and_capture_error
    )

    def publish_with_deterministic_dispatch_order(session, **kwargs):
        summary = publish_due_schedules(session, **kwargs)
        publication_summaries.append(summary)
        return summary

    def challenge_event_ids(session_factory, family, family_filter, limit):
        selected = automation_event_ids(session_factory, family, family_filter, limit)
        if not selected:
            return []
        with session_factory() as session:
            allowed = set(
                session.scalars(
                    select(MessageOutbox.id).where(
                        MessageOutbox.challenge_id == challenge_id,
                        MessageOutbox.id.in_(selected),
                    )
                ).all()
            )
        return [event_id for event_id in selected if event_id in allowed]

    monkeypatch.setattr(
        run_once, "publish_due_schedules", publish_with_deterministic_dispatch_order
    )
    monkeypatch.setattr(dispatcher, "_automation_event_ids", challenge_event_ids)
    monkeypatch.setattr(scheduling, "_verify_destination", lambda *args, **kwargs: None)
    monkeypatch.setattr(run_once, "_acquire_run_lock", lambda _sessions: object())
    monkeypatch.setattr(
        run_once,
        "_release_run_lock",
        lambda _connection, deadline_token: run_once.end_run_window(deadline_token),
    )
    monkeypatch.setattr(
        run_once,
        "TelegramBotClient",
        lambda settings: TelegramBotClient(settings, transport),
    )
    sessions = sessionmaker(
        bind=integration_session.connection(),
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    settings = Settings(
        _env_file=None,
        automation_enabled=True,
        telegram_enabled=True,
        telegram_bot_token=SecretStr(f"{bot_id}:AAAAAAAAAAAAAAAAAAAA"),
        telegram_webhook_bot_id=bot_id,
        telegram_link_token_pepper=SecretStr("C" * 43),
    )

    def run_at_offset(_minutes: int = 0):
        # Each pass is a real runner invocation. Deterministic DB evidence below
        # advances lifecycle timestamps while the outer transaction rolls back.
        return run_once.run_pass(settings, sessions)

    result = run_at_offset()

    assert len(publication_summaries) == 1
    assert publication_summaries[0].published == 1, publication_errors
    assert publication_summaries[0].failed == 0
    assert result.status == "completed", result.stages
    assert transport.methods.count("sendPoll") == 1
    assert (
        integration_session.scalar(
            select(Challenge.status).where(Challenge.id == challenge_id)
        )
        == "published"
    )
    assert (
        integration_session.scalar(
            select(ChallengePublicationSchedule.status).where(
                ChallengePublicationSchedule.challenge_id == challenge_id
            )
        )
        == "published"
    )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeParticipant)
            .where(ChallengeParticipant.challenge_id == challenge_id)
        )
        == 2
    )
    publication = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge_id,
            MessageOutbox.event_type == "challenge_published",
        )
    )
    assert publication is not None
    integration_session.refresh(publication)
    assert publication.delivery_status == "sent", (
        result.stages,
        publication.attempt_count,
        publication.claimed_at,
        publication.provider_reference,
        publication.last_error,
        transport.methods,
    )
    association = integration_session.scalar(
        select(ProviderPollAssociation).where(
            ProviderPollAssociation.challenge_id == challenge_id
        )
    )
    assert association is not None
    assert association.provider_poll_id == transport.poll_id
    assert association.publication_outbox_id == publication.id
    assert "is_correct" not in str(publication.payload)

    participants = list(
        integration_session.scalars(
            select(ChallengeParticipant)
            .where(ChallengeParticipant.challenge_id == challenge_id)
            .order_by(ChallengeParticipant.student_id)
        ).all()
    )
    assert len(participants) == 2
    for index, participant in enumerate(participants, start=1):
        integration_session.add(
            StudentExternalIdentity(
                student_id=participant.student_id,
                provider="telegram",
                provider_account_id=str(bot_id),
                provider_user_id=str(bot_id + index),
                verified_at=integration_session.scalar(
                    select(func.clock_timestamp() - text("interval '20 minutes'"))
                ),
            )
        )
    integration_session.flush()
    inbound_settings = Settings(
        _env_file=None,
        telegram_webhook_bot_id=bot_id,
        telegram_link_token_pepper=SecretStr("C" * 43),
    )

    class HistoricalReceiptFunctions:
        def __getattr__(self, name):
            if name == "clock_timestamp":
                return lambda: func.clock_timestamp() - text("interval '9 minutes'")
            return getattr(func, name)

    def receive_answer(update_id: int, student_number: int, option_index: int) -> None:
        normalized = normalize_telegram_update(
            {
                "update_id": update_id,
                "poll_answer": {
                    "poll_id": transport.poll_id,
                    "user": {"id": bot_id + student_number, "is_bot": False},
                    "option_ids": [option_index],
                    "option_persistent_ids": [
                        "dc69-option-first"
                        if option_index == 0
                        else "dc69-option-second"
                    ],
                },
            },
            inbound_settings,
        )
        assert normalized is not None
        original_functions = inbound_repository.func
        inbound_repository.func = HistoricalReceiptFunctions()
        try:
            assert persist_inbound_update(
                integration_session, inbound_settings, normalized
            ).accepted
        finally:
            inbound_repository.func = original_functions

    receive_answer(7_600_000_001, 1, 0)
    receive_answer(7_600_000_002, 2, 1)
    integration_session.flush()
    intake_state = (
        integration_session.execute(
            text(
                "SELECT event_kind,status,last_error_code,attempt_count,"
                "received_at,available_at "
                "FROM messaging_inbound_updates WHERE provider_account_id=:account "
                "ORDER BY provider_sequence"
            ),
            {"account": str(bot_id)},
        )
        .mappings()
        .all()
    )

    result = run_at_offset(10)
    integration_session.expire_all()
    runner_state = (
        integration_session.execute(
            text(
                "SELECT event_kind,status,last_error_code,attempt_count,"
                "received_at,available_at "
                "FROM messaging_inbound_updates WHERE provider_account_id=:account "
                "ORDER BY provider_sequence"
            ),
            {"account": str(bot_id)},
        )
        .mappings()
        .all()
    )
    assert result.status == "completed", result.stages
    assert all(row["status"] == "processed" for row in runner_state), {
        "intake": [dict(row) for row in intake_state],
        "after_runner": [dict(row) for row in runner_state],
        "stages": result.stages,
    }
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponse)
            .where(ChallengeResponse.challenge_id == challenge_id)
        )
        == 2
    ), {
        "intake": [dict(row) for row in intake_state],
        "after_runner": [dict(row) for row in runner_state],
        "stages": result.stages,
    }
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponseFinalization)
            .where(ChallengeResponseFinalization.challenge_id == challenge_id)
        )
        == 2
    )
    assert (
        integration_session.scalar(
            select(Challenge.status).where(Challenge.id == challenge_id)
        )
        == "closed"
    )
    correct_notification = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge_id,
            MessageOutbox.event_type == "private_correct_congratulations",
        )
    )
    assert correct_notification is not None
    assert correct_notification.delivery_status == "pending"

    result = run_at_offset(70)
    assert result.status == "completed", result.stages
    integration_session.expire_all()
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponseFinalization)
            .where(ChallengeResponseFinalization.challenge_id == challenge_id)
        )
        == 2
    )
    assert (
        integration_session.scalar(
            select(Challenge.status).where(Challenge.id == challenge_id)
        )
        == "closed"
    )
    assert transport.methods.count("stopPoll") == 1
    closure_evidence = integration_session.scalar(
        select(ProviderPollClosureEvidence).where(
            ProviderPollClosureEvidence.challenge_id == challenge_id
        )
    )
    closure_event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge_id,
            MessageOutbox.event_type == "challenge_closed",
        )
    )
    assert closure_evidence is not None, (
        transport.methods,
        None
        if closure_event is None
        else (closure_event.delivery_status, closure_event.last_error),
    )
    assert closure_evidence.evidence_source == "stop_poll_result"
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeScoreSettlement)
            .where(ChallengeScoreSettlement.challenge_id == challenge_id)
        )
        == 1
    )
    settlement = integration_session.scalar(
        select(ChallengeScoreSettlement).where(
            ChallengeScoreSettlement.challenge_id == challenge_id
        )
    )
    assert settlement is not None
    assert (
        settlement.participant_count,
        settlement.answered_count,
        settlement.correct_count,
    ) == (2, 2, 1)
    points = list(
        integration_session.scalars(
            select(PointTransaction)
            .where(PointTransaction.challenge_id == challenge_id)
            .order_by(PointTransaction.student_id)
        ).all()
    )
    assert sorted((row.outcome, row.points) for row in points) == [
        ("correct", 10),
        ("incorrect", 0),
    ]
    badges = list(
        integration_session.scalars(
            select(StudentBadge).where(
                StudentBadge.challenge_id == challenge_id,
                StudentBadge.badge_code == "daily_star",
            )
        ).all()
    )
    assert len(badges) == 1
    required_events = (
        "final_group_explanation",
        "private_correct_congratulations",
        "private_incorrect_explanation",
    )
    for _ in range(8):
        result = run_at_offset()
        assert result.status == "completed", result.stages
    integration_session.expire_all()
    for event_type in required_events:
        outbox_rows = list(
            integration_session.scalars(
                select(MessageOutbox).where(
                    MessageOutbox.challenge_id == challenge_id,
                    MessageOutbox.event_type == event_type,
                )
            ).all()
        )
        assert len(outbox_rows) == 1, event_type
        assert outbox_rows[0].delivery_status == "sent", event_type

    # Repeated real runner invocations use deterministic later database time.
    for _ in range(3):
        result = run_at_offset()
        assert result.status == "completed", result.stages
    integration_session.expire_all()
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeScoreSettlement)
            .where(ChallengeScoreSettlement.challenge_id == challenge_id)
        )
        == 1
    )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(PointTransaction)
            .where(PointTransaction.challenge_id == challenge_id)
        )
        == 2
    )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(StudentBadge)
            .where(
                StudentBadge.challenge_id == challenge_id,
                StudentBadge.badge_code == "daily_star",
            )
        )
        == 1
    )
    for event_type in required_events:
        assert (
            integration_session.scalar(
                select(func.count())
                .select_from(MessageOutbox)
                .where(
                    MessageOutbox.challenge_id == challenge_id,
                    MessageOutbox.event_type == event_type,
                )
            )
            == 1
        )
    assert transport.methods.count("sendPoll") == 1
    assert transport.methods.count("stopPoll") == 1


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


@pytest.mark.parametrize("grant_state", ["missing", "revoked"])
def test_due_publication_rejects_missing_or_revoked_automation_grant(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
    grant_state: str,
) -> None:
    challenge_id = _add_due_schedule(integration_session, profile_identity)
    if grant_state == "missing":
        integration_session.execute(
            text(
                "UPDATE challenge_publication_schedules SET "
                "automation_authorized_by_user_profile_id=NULL,"
                "automation_authorized_at=NULL,automation_authorized_version=NULL "
                "WHERE challenge_id=:id"
            ),
            {"id": challenge_id},
        )
    else:
        integration_session.execute(
            text(
                "UPDATE challenge_publication_schedules "
                "SET automation_revoked_at=now() "
                "WHERE challenge_id=:id"
            ),
            {"id": challenge_id},
        )
    monkeypatch.setattr(scheduling, "_verify_destination", lambda *args: None)
    with _service_session(integration_session) as service_session:
        summary = scheduling.publish_due_schedules(service_session)

    assert summary.published == 0
    assert summary.held + summary.failed == 1
    assert (
        integration_session.execute(
            text("SELECT status FROM challenges WHERE id=:id"), {"id": challenge_id}
        ).scalar_one()
        == "draft"
    )


@pytest.mark.parametrize("authorization_change", ["suspended", "role-removed"])
def test_due_publication_revalidates_stale_approver_authorization(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
    authorization_change: str,
) -> None:
    challenge_id = _add_due_schedule(integration_session, profile_identity)
    monkeypatch.setattr(scheduling, "_verify_destination", lambda *args: None)
    with _service_session(integration_session) as service_session:
        cached_approver = service_session.get(UserProfile, profile_identity)
        assert (
            cached_approver is not None and cached_approver.account_status == "active"
        )
        service_session.commit()
        if authorization_change == "suspended":
            integration_session.execute(
                text(
                    "UPDATE user_profiles SET account_status='suspended' WHERE id=:id"
                ),
                {"id": profile_identity},
            )
        else:
            integration_session.execute(
                text("DELETE FROM user_profile_roles WHERE profile_id=:id"),
                {"id": profile_identity},
            )
        summary = scheduling.publish_due_schedules(service_session)

    assert summary.published == 0
    assert summary.failed == 1
    assert (
        integration_session.execute(
            text("SELECT status FROM challenges WHERE id=:id"), {"id": challenge_id}
        ).scalar_one()
        == "draft"
    )


def test_publication_limit_counts_successes_and_leaves_fair_continuation(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocked_ids = [
        _add_due_schedule(integration_session, profile_identity, add_mapping=False)
        for _ in range(3)
    ]
    eligible_ids = [
        _add_due_schedule(integration_session, profile_identity) for _ in range(12)
    ]
    monkeypatch.setattr(scheduling, "_verify_destination", lambda *args: None)

    with _service_session(integration_session) as service_session:
        first = scheduling.publish_due_schedules(service_session)
        second = scheduling.publish_due_schedules(service_session)

    assert first.scanned <= scheduling.MAX_PUBLICATION_CANDIDATES
    assert first.published == scheduling.MAX_PUBLICATIONS_PER_PASS
    assert first.held == len(blocked_ids)
    assert second.published == len(eligible_ids) - first.published
    published = integration_session.execute(
        text(
            "SELECT count(*) FROM challenges WHERE id = ANY(:ids) "
            "AND status='published'"
        ),
        {"ids": eligible_ids},
    ).scalar_one()
    assert published == len(eligible_ids)
    assert integration_session.execute(
        text("SELECT count(*) FROM challenges WHERE id = ANY(:ids) AND status='draft'"),
        {"ids": blocked_ids},
    ).scalar_one() == len(blocked_ids)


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
        == "0030_automation_stage_cursors"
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
        (
            "UPDATE challenge_publication_schedules SET "
            "automation_authorized_by_user_profile_id=:actor,"
            "automation_authorized_at=now(),automation_authorized_version=version+1 "
            "WHERE challenge_id=:id",
            {"id": schedule_id, "actor": profile_identity},
            "ck_challenge_publication_schedules_grant_provenance",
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
