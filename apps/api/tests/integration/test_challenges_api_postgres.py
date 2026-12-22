"""Guarded PostgreSQL coverage for staff challenge service persistence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.challenges import services
from app.modules.challenges.schemas import ChallengeCreate, ChallengeUpdate
from app.modules.groups.services import remove_member
from app.modules.questions.models import Question
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile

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

    invalid_day = ChallengeCreate(
        learning_group_id=group_id,
        question_id=question_id,
        challenge_date=local_now.date(),
        closes_at=local_now + timedelta(days=1),
    )

    with Session(
        bind=integration_session.connection(),
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    ) as service_session:
        with pytest.raises(HTTPException) as invalid_deadline:
            services.create_challenge(service_session, current, invalid_day)
        assert invalid_deadline.value.status_code == 422
        created = services.create_challenge(service_session, current, request)
        assert created.status == "draft"
        assert created.created_by_user_profile_id == identity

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
            ChallengeUpdate(time_zone="Asia/Colombo"),
        )
        assert changed_zone.time_zone == "Asia/Colombo"
        assert changed_zone.closes_at == original_deadline
        with pytest.raises(HTTPException) as mismatched_zone:
            services.update_challenge(
                service_session,
                current,
                created.id,
                ChallengeUpdate(time_zone="Pacific/Kiritimati"),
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

        with pytest.raises(HTTPException) as publication:
            services.publish_challenge(service_session, current, created.id)
        assert publication.value.status_code == 503
        assert (
            service_session.execute(
                text("SELECT status FROM challenges WHERE id=:id"),
                {"id": created.id},
            ).scalar_one()
            == "draft"
        )

        service_session.execute(
            text(
                "UPDATE challenges SET status='published',"
                "published_at=clock_timestamp() "
                "WHERE id=:id"
            ),
            {"id": created.id},
        )
        service_session.commit()
        with pytest.raises(HTTPException) as closure:
            services.close_challenge(service_session, current, created.id)
        assert closure.value.status_code == 503
        assert (
            service_session.execute(
                text("SELECT status FROM challenges WHERE id=:id"),
                {"id": created.id},
            ).scalar_one()
            == "published"
        )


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
                group, _, students, locked_class = services._lock_publication_context(
                    session, current, group_id=group_id, question_id=question.id
                )
                assert group.id == group_id
                assert len(students) <= 1
                assert locked_class.id == class_id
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


def _cleanup_roster_context(engine, identity, group_id, student_id) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM group_memberships WHERE student_id=:id"),
            {"id": student_id},
        )
        connection.execute(
            text("DELETE FROM students WHERE id=:id"), {"id": student_id}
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
