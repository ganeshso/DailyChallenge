"""Guarded PostgreSQL coverage for staff challenge service persistence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier, Event
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.challenges import services
from app.modules.challenges.models import Challenge
from app.modules.challenges.schemas import ChallengeCreate, ChallengeUpdate
from app.modules.groups.services import add_member, remove_member
from app.modules.messaging.dispatcher import dispatch_outbox_events
from app.modules.messaging.providers.fake import FakeMessagingProvider
from app.modules.questions.models import Question
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile
from tests.integration_support.outbox import challenge_scoped_sessionmaker

pytestmark = pytest.mark.integration


def test_challenge_create_persists_draft_and_maps_duplicate_conflict(
    integration_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = uuid4()
    token = uuid4().hex
    integration_session.execute(
        text(
            "INSERT INTO auth.users "
            "(id,aud,role,email,raw_app_meta_data,raw_user_meta_data,created_at,"
            "updated_at,is_anonymous) VALUES (:id,'authenticated','authenticated',"
            ":email,'{}','{}',now(),now(),false)"
        ),
        {"id": identity, "email": f"dc54-{token}@example.test"},
    )
    integration_session.execute(
        text("INSERT INTO user_profiles(id,display_name) VALUES (:id,'DC-54 test')"),
        {"id": identity},
    )
    integration_session.execute(
        text("INSERT INTO user_profile_roles(profile_id,role) VALUES (:id,'teacher')"),
        {"id": identity},
    )
    current = ActiveUserProfile(
        profile=UserProfile(
            id=identity, display_name="DC-54 test", account_status="active"
        ),
        roles=frozenset({ApplicationRole.TEACHER}),
    )
    class_id = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3 AND status='active'")
    ).scalar_one()
    subject_id = integration_session.execute(
        text("INSERT INTO subjects(name) VALUES (:name) RETURNING id"),
        {"name": f"DC-54 {token}"},
    ).scalar_one()
    topic_id = integration_session.execute(
        text("INSERT INTO topics(subject_id,name) VALUES (:id,:name) RETURNING id"),
        {"id": subject_id, "name": f"Topic {token}"},
    ).scalar_one()
    integration_session.execute(
        text(
            "INSERT INTO topic_academic_classes(topic_id,academic_class_id) "
            "VALUES (:topic,:class)"
        ),
        {"topic": topic_id, "class": class_id},
    )
    question_id = integration_session.execute(
        text(
            "INSERT INTO questions(topic_id,academic_class_id,question_text,"
            "difficulty,status) VALUES (:topic,:class,'DC-54 prompt','easy',"
            "'draft') RETURNING id"
        ),
        {"topic": topic_id, "class": class_id},
    ).scalar_one()
    integration_session.execute(
        text(
            "INSERT INTO question_options(question_id,option_text,display_order,"
            "is_correct) VALUES (:id,'Correct',1,true),(:id,'Other',2,false)"
        ),
        {"id": question_id},
    )
    integration_session.execute(
        text("UPDATE questions SET status='in_review' WHERE id=:id"),
        {"id": question_id},
    )
    integration_session.execute(
        text("UPDATE questions SET status='published' WHERE id=:id"),
        {"id": question_id},
    )
    group_id = integration_session.execute(
        text(
            "INSERT INTO learning_groups(name,owner_user_profile_id,academic_class_id) "
            "VALUES (:name,:owner,:class) RETURNING id"
        ),
        {"name": f"DC-54 group {token}", "owner": identity, "class": class_id},
    ).scalar_one()
    local_now = datetime.now(ZoneInfo("Asia/Kolkata"))
    request = ChallengeCreate(
        learning_group_id=group_id,
        question_id=question_id,
        challenge_date=local_now.date(),
        closes_at=local_now.replace(hour=23, minute=59, second=59, microsecond=0),
    )

    with Session(
        bind=integration_session.connection(),
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    ) as service_session:
        created = services.create_challenge(service_session, current, request)
        assert created.status == "draft"
        assert created.created_by_user_profile_id == identity
        assert created.poll_duration_minutes == 240
        assert created.answer_revision_minutes == 5
        assert created.participation_threshold_percent == 60
        assert created.participation_evaluation_delay_minutes == 60
        assert created.private_explanation_delay_minutes == 60
        assert created.early_completion_threshold_percent == 100

        with pytest.raises(HTTPException) as error:
            services.create_challenge(service_session, current, request)
        assert error.value.status_code == 409
        assert (
            error.value.detail == "A challenge already exists for this group and date."
        )

        unauthorized = ActiveUserProfile(
            profile=UserProfile(
                id=uuid4(), display_name="Other teacher", account_status="active"
            ),
            roles=frozenset({ApplicationRole.TEACHER}),
        )
        with pytest.raises(HTTPException) as not_found:
            services.get_challenge(service_session, unauthorized, created.id)
        assert not_found.value.status_code == 404

        original_deadline = created.closes_at
        lock_groups = services.repository.lock_groups
        concurrent_change_applied = False

        def change_row_after_snapshot(session, group_ids):
            nonlocal concurrent_change_applied
            groups = lock_groups(session, group_ids)
            if not concurrent_change_applied:
                concurrent_change_applied = True
                session.execute(
                    text(
                        "UPDATE challenges SET challenge_date=challenge_date + 1 "
                        "WHERE id=:id"
                    ),
                    {"id": created.id},
                )
            return groups

        monkeypatch.setattr(
            services.repository, "lock_groups", change_row_after_snapshot
        )
        with pytest.raises(HTTPException) as concurrent_patch:
            services.update_challenge(
                service_session,
                current,
                created.id,
                ChallengeUpdate(time_zone="Asia/Colombo"),
            )
        assert concurrent_patch.value.status_code == 409
        monkeypatch.setattr(services.repository, "lock_groups", lock_groups)

        changed_zone = services.update_challenge(
            service_session,
            current,
            created.id,
            ChallengeUpdate(
                time_zone="Asia/Colombo",
                poll_duration_minutes=120,
                answer_revision_minutes=7,
                participation_threshold_percent=60,
                participation_evaluation_delay_minutes=90,
                private_explanation_delay_minutes=30,
                early_completion_threshold_percent=100,
            ),
        )
        assert changed_zone.time_zone == "Asia/Colombo"
        assert changed_zone.closes_at == original_deadline
        assert changed_zone.poll_duration_minutes == 120
        assert changed_zone.answer_revision_minutes == 7
        assert changed_zone.participation_evaluation_delay_minutes == 90
        assert changed_zone.private_explanation_delay_minutes == 30
        with pytest.raises(HTTPException) as mismatched_zone:
            services.update_challenge(
                service_session,
                current,
                created.id,
                ChallengeUpdate(time_zone="Not/AZone"),
            )
        assert mismatched_zone.value.status_code == 422

        student_id = service_session.execute(
            text(
                "INSERT INTO students(display_name,academic_class_id) "
                "VALUES ('DC-54 eligible',:class) RETURNING id"
            ),
            {"class": class_id},
        ).scalar_one()
        service_session.execute(
            text(
                "INSERT INTO group_memberships(learning_group_id,student_id) "
                "VALUES (:group,:student)"
            ),
            {"group": group_id, "student": student_id},
        )
        service_session.commit()

        add_event = services.outbox_repository.add_event

        def fail_outbox_insert(*args, **kwargs):
            raise SQLAlchemyError("simulated outbox insert failure")

        monkeypatch.setattr(services.outbox_repository, "add_event", fail_outbox_insert)
        with pytest.raises(HTTPException) as publication_rollback:
            services.publish_challenge(service_session, current, created.id)
        assert publication_rollback.value.status_code == 503
        assert (
            service_session.execute(
                text("SELECT status FROM challenges WHERE id=:id"), {"id": created.id}
            ).scalar_one()
            == "draft"
        )
        assert (
            service_session.execute(
                text(
                    "SELECT count(*) FROM challenge_participants WHERE challenge_id=:id"
                ),
                {"id": created.id},
            ).scalar_one()
            == 0
        )
        assert (
            service_session.execute(
                text("SELECT count(*) FROM message_outbox WHERE challenge_id=:id"),
                {"id": created.id},
            ).scalar_one()
            == 0
        )
        monkeypatch.setattr(services.outbox_repository, "add_event", add_event)

        published = services.publish_challenge(service_session, current, created.id)
        assert published.status == "published"
        assert published.closes_at == published.published_at + timedelta(
            minutes=published.poll_duration_minutes
        )
        assert published.eligible_participant_count == 1
        assert published.participation_required_count == 1
        assert published.early_completion_required_count == 1
        poll_payload = service_session.execute(
            text(
                "SELECT payload FROM message_outbox "
                "WHERE challenge_id=:id AND event_type='challenge_published'"
            ),
            {"id": created.id},
        ).scalar_one()
        assert (
            datetime.fromisoformat(
                str(poll_payload["closes_at"]).replace("Z", "+00:00")
            )
            == published.closes_at
        )
        assert "first valid answer" in poll_payload["question_text"]
        with pytest.raises(HTTPException) as frozen_settings:
            services.update_challenge(
                service_session,
                current,
                created.id,
                ChallengeUpdate(poll_duration_minutes=120),
            )
        assert frozen_settings.value.status_code == 409
        assert (
            service_session.execute(
                text("SELECT status FROM challenges WHERE id=:id"),
                {"id": created.id},
            ).scalar_one()
            == "published"
        )
        assert (
            service_session.execute(
                text(
                    "SELECT count(*) FROM challenge_participants WHERE challenge_id=:id"
                ),
                {"id": created.id},
            ).scalar_one()
            == 1
        )
        assert (
            service_session.execute(
                text(
                    "SELECT count(*) FROM message_outbox "
                    "WHERE challenge_id=:id AND event_type='challenge_published'"
                ),
                {"id": created.id},
            ).scalar_one()
            == 1
        )

        service_session.execute(
            text(
                "UPDATE group_memberships SET status='inactive', deactivated_at=now() "
                "WHERE learning_group_id=:group AND student_id=:student"
            ),
            {"group": group_id, "student": student_id},
        )
        repeated_publication = services.publish_challenge(
            service_session, current, created.id
        )
        assert repeated_publication.status == "published"
        assert (
            service_session.execute(
                text(
                    "SELECT count(*) FROM challenge_participants WHERE challenge_id=:id"
                ),
                {"id": created.id},
            ).scalar_one()
            == 1
        )
        assert (
            service_session.execute(
                text("SELECT count(*) FROM message_outbox WHERE challenge_id=:id"),
                {"id": created.id},
            ).scalar_one()
            == 1
        )

        monkeypatch.setattr(services.outbox_repository, "add_event", fail_outbox_insert)
        with pytest.raises(HTTPException) as closure_rollback:
            services.close_challenge(service_session, current, created.id)
        assert closure_rollback.value.status_code == 503
        assert (
            service_session.execute(
                text("SELECT status FROM challenges WHERE id=:id"), {"id": created.id}
            ).scalar_one()
            == "published"
        )
        assert (
            service_session.execute(
                text(
                    "SELECT count(*) FROM message_outbox "
                    "WHERE challenge_id=:id AND event_type='challenge_closed'"
                ),
                {"id": created.id},
            ).scalar_one()
            == 0
        )
        monkeypatch.setattr(services.outbox_repository, "add_event", add_event)

        closed = services.close_challenge(service_session, current, created.id)
        assert closed.status == "closed"
        first_closed_at = closed.closed_at
        repeated_close = services.close_challenge(service_session, current, created.id)
        assert repeated_close.closed_at == first_closed_at
        assert (
            service_session.execute(
                text("SELECT status FROM challenges WHERE id=:id"),
                {"id": created.id},
            ).scalar_one()
            == "closed"
        )
        assert (
            service_session.execute(
                text(
                    "SELECT count(*) FROM message_outbox "
                    "WHERE challenge_id=:id AND event_type='challenge_closed'"
                ),
                {"id": created.id},
            ).scalar_one()
            == 1
        )

        fake_provider = FakeMessagingProvider()
        dispatch_sessions = challenge_scoped_sessionmaker(
            bind=service_session.connection(),
            challenge_id=created.id,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
        )
        assert dispatch_outbox_events(dispatch_sessions, fake_provider) == 1
        publication_event = service_session.execute(
            text(
                "SELECT delivery_status,provider_reference FROM message_outbox "
                "WHERE challenge_id=:id AND event_type='challenge_published'"
            ),
            {"id": created.id},
        ).one()
        assert publication_event.delivery_status == "sent"
        assert publication_event.provider_reference
        assert all(call.operation.value != "close_poll" for call in fake_provider.calls)
        assert dispatch_outbox_events(dispatch_sessions, fake_provider) == 1
        assert fake_provider.calls[-1].operation.value == "close_poll"
        assert fake_provider.calls[-1].outcome.value == "accepted"


def test_publication_roster_locks_follow_membership_order_concurrently(
    migrated_integration_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Roster preflight and student removal serialize without a lock cycle."""
    identity, group_id, class_id, student_id = _committed_roster_context(
        migrated_integration_engine
    )
    question = Question(
        id=uuid4(),
        topic_id=uuid4(),
        academic_class_id=class_id,
        question_text="Concurrent question",
        difficulty="easy",
        status="published",
    )
    monkeypatch.setattr(
        services.question_repository, "get_question", lambda *args, **kwargs: question
    )
    monkeypatch.setattr(
        services, "_require_published_question", lambda *args, **kwargs: question
    )
    current = ActiveUserProfile(
        profile=UserProfile(
            id=identity, display_name="DC-54 lock order", account_status="active"
        ),
        roles=frozenset({ApplicationRole.TEACHER}),
    )
    start = Barrier(2)

    def publication_preflight() -> None:
        start.wait(timeout=3)
        with Session(migrated_integration_engine) as session:
            try:
                context = services._lock_publication_context(
                    session, current, group_id=group_id, question_id=question.id
                )
                assert context.group.id == group_id
                assert len(context.eligible_students) <= 1
                assert context.academic_class.id == class_id
            except HTTPException as error:
                assert error.status_code == 409

    def remove_student() -> None:
        start.wait(timeout=3)
        with Session(migrated_integration_engine) as session:
            remove_member(session, current, group_id, student_id)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            preflight = executor.submit(publication_preflight)
            leave = executor.submit(remove_student)
            preflight.result(timeout=8)
            leave.result(timeout=8)
    finally:
        _cleanup_roster_context(
            migrated_integration_engine, identity, group_id, student_id
        )


def test_concurrent_membership_addition_rejects_stale_publication_roster(
    integration_session: Session,
    migrated_integration_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An add between candidate read and group lock returns 409 without a snapshot."""
    identity, group_id, class_id, existing_student_id = _committed_roster_context(
        migrated_integration_engine
    )
    with migrated_integration_engine.begin() as connection:
        added_student_id = connection.execute(
            text(
                "INSERT INTO students(display_name,academic_class_id) "
                "VALUES ('DC-55 concurrently added',:class) RETURNING id"
            ),
            {"class": class_id},
        ).scalar_one()

    current = ActiveUserProfile(
        profile=UserProfile(
            id=identity, display_name="DC-55 membership race", account_status="active"
        ),
        roles=frozenset({ApplicationRole.TEACHER}),
    )
    question = Question(
        id=uuid4(),
        topic_id=uuid4(),
        academic_class_id=class_id,
        question_text="DC-55 concurrent roster question",
        difficulty="easy",
        status="published",
    )
    monkeypatch.setattr(
        services.question_repository,
        "get_question",
        lambda *args, **kwargs: question,
    )
    monkeypatch.setattr(
        services,
        "_require_published_question",
        lambda *args, **kwargs: question,
    )
    local_now = datetime.now(ZoneInfo("Asia/Kolkata"))
    challenge = Challenge(
        id=uuid4(),
        learning_group_id=group_id,
        question_id=question.id,
        created_by_user_profile_id=identity,
        challenge_date=local_now.date(),
        time_zone="Asia/Kolkata",
        closes_at=local_now.replace(hour=23, minute=59, second=59, microsecond=0),
    )
    monkeypatch.setattr(
        services.repository,
        "get_challenge",
        lambda *args, **kwargs: challenge,
    )

    candidate_read = Event()
    membership_added = Event()
    lock_candidate_students = services.repository.lock_students_by_ids

    def pause_after_candidate_read(session, candidate_ids):
        assert candidate_ids == [existing_student_id]
        candidate_read.set()
        assert membership_added.wait(timeout=8)
        return lock_candidate_students(session, candidate_ids)

    monkeypatch.setattr(
        services.repository, "lock_students_by_ids", pause_after_candidate_read
    )

    def add_member_concurrently() -> None:
        assert candidate_read.wait(timeout=8)
        try:
            with Session(migrated_integration_engine) as membership_session:
                add_member(membership_session, current, group_id, added_student_id)
        finally:
            membership_added.set()

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            membership_update = executor.submit(add_member_concurrently)
            with pytest.raises(HTTPException) as stale_roster:
                services.publish_challenge(integration_session, current, challenge.id)
            membership_update.result(timeout=8)
        assert stale_roster.value.status_code == 409
        with Session(migrated_integration_engine) as verify_session:
            persisted_count = verify_session.execute(
                text(
                    "SELECT count(*) FROM challenge_participants "
                    "WHERE challenge_id=:challenge"
                ),
                {"challenge": challenge.id},
            ).scalar_one()
        assert persisted_count == 0
    finally:
        _cleanup_roster_context(
            migrated_integration_engine,
            identity,
            group_id,
            existing_student_id,
            extra_student_ids=[added_student_id],
        )


def _committed_roster_context(engine):
    identity = uuid4()
    token = uuid4().hex
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO auth.users "
                "(id,aud,role,email,raw_app_meta_data,raw_user_meta_data,created_at,"
                "updated_at,is_anonymous) VALUES (:id,'authenticated','authenticated',"
                ":email,'{}','{}',now(),now(),false)"
            ),
            {"id": identity, "email": f"dc54-lock-{token}@example.test"},
        )
        connection.execute(
            text(
                "INSERT INTO user_profiles(id,display_name) VALUES (:id,'DC-54 lock')"
            ),
            {"id": identity},
        )
        connection.execute(
            text(
                "INSERT INTO user_profile_roles(profile_id,role) VALUES (:id,'teacher')"
            ),
            {"id": identity},
        )
        class_id = connection.execute(
            text(
                "SELECT id FROM academic_classes "
                "WHERE grade_level=3 AND status='active'"
            )
        ).scalar_one()
        group_id = connection.execute(
            text(
                "INSERT INTO learning_groups("
                "name,owner_user_profile_id,academic_class_id) "
                "VALUES (:name,:owner,:class) RETURNING id"
            ),
            {"name": f"DC-54 lock {token}", "owner": identity, "class": class_id},
        ).scalar_one()
        student_id = connection.execute(
            text(
                "INSERT INTO students(display_name,academic_class_id) "
                "VALUES ('DC-54 lock student',:class) RETURNING id"
            ),
            {"class": class_id},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO group_memberships(learning_group_id,student_id) "
                "VALUES (:group,:student)"
            ),
            {"group": group_id, "student": student_id},
        )
    return identity, group_id, class_id, student_id


def _cleanup_roster_context(
    engine, identity, group_id, student_id, *, extra_student_ids=()
) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM group_memberships WHERE learning_group_id=:group"),
            {"group": group_id},
        )
        for cleanup_student_id in (student_id, *extra_student_ids):
            connection.execute(
                text("DELETE FROM students WHERE id=:id"),
                {"id": cleanup_student_id},
            )
        connection.execute(
            text("DELETE FROM learning_groups WHERE id=:id"), {"id": group_id}
        )
        connection.execute(
            text("DELETE FROM user_profiles WHERE id=:id"), {"id": identity}
        )
        connection.execute(
            text("DELETE FROM auth.users WHERE id=:id"), {"id": identity}
        )
