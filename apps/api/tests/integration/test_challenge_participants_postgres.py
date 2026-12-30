"""Guarded PostgreSQL tests for immutable challenge eligibility snapshots."""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.modules.challenges import repository, services
from app.modules.challenges.models import Challenge
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile

pytestmark = pytest.mark.integration


def test_participant_snapshot_is_complete_atomic_and_immutable(
    integration_session: Session,
) -> None:
    token = uuid4().hex
    identity = uuid4()
    integration_session.execute(
        text("""INSERT INTO auth.users
            (id, aud, role, email, raw_app_meta_data, raw_user_meta_data,
             created_at, updated_at, is_anonymous)
            VALUES (:id, 'authenticated', 'authenticated', :email, '{}', '{}',
                    now(), now(), false)"""),
        {"id": identity, "email": f"dc55-{token}@example.test"},
    )
    integration_session.execute(
        text("INSERT INTO user_profiles(id,display_name) VALUES (:id,'DC-55 teacher')"),
        {"id": identity},
    )
    integration_session.execute(
        text("INSERT INTO user_profile_roles(profile_id,role) VALUES (:id,'teacher')"),
        {"id": identity},
    )
    class_id = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3 AND status='active'")
    ).scalar_one()
    subject_id = integration_session.execute(
        text("INSERT INTO subjects(name) VALUES (:name) RETURNING id"),
        {"name": f"DC-55 {token}"},
    ).scalar_one()
    topic_id = integration_session.execute(
        text("INSERT INTO topics(subject_id,name) VALUES (:id,:name) RETURNING id"),
        {"id": subject_id, "name": f"Topic {token}"},
    ).scalar_one()
    integration_session.execute(
        text(
            "INSERT INTO topic_academic_classes(topic_id, academic_class_id) "
            "VALUES (:t, :c)"
        ),
        {"t": topic_id, "c": class_id},
    )
    question_id = integration_session.execute(
        text("""INSERT INTO questions(
                topic_id, academic_class_id, question_text, difficulty)
            VALUES (:topic, :class, 'DC-55 question', 'easy') RETURNING id"""),
        {"topic": topic_id, "class": class_id},
    ).scalar_one()
    integration_session.execute(
        text("""INSERT INTO question_options(
                question_id, option_text, display_order, is_correct)
             VALUES (:q, 'A', 1, true), (:q, 'B', 2, false)"""),
        {"q": question_id},
    )
    integration_session.execute(
        text("UPDATE questions SET status='in_review' WHERE id=:q"), {"q": question_id}
    )
    integration_session.execute(
        text("UPDATE questions SET status='published' WHERE id=:q"), {"q": question_id}
    )
    group_id = integration_session.execute(
        text("""INSERT INTO learning_groups(
                name, owner_user_profile_id, academic_class_id)
            VALUES (:name, :owner, :class) RETURNING id"""),
        {"name": f"DC-55 group {token}", "owner": identity, "class": class_id},
    ).scalar_one()
    student_ids = []
    for display_name in ("Eligible one", "Eligible two"):
        student_id = integration_session.execute(
            text(
                "INSERT INTO students(display_name, academic_class_id) "
                "VALUES (:name, :class) RETURNING id"
            ),
            {"name": display_name, "class": class_id},
        ).scalar_one()
        student_ids.append(student_id)
        integration_session.execute(
            text(
                "INSERT INTO group_memberships(learning_group_id, student_id) "
                "VALUES (:g, :s)"
            ),
            {"g": group_id, "s": student_id},
        )
    inactive_id = integration_session.execute(
        text(
            "INSERT INTO students(display_name, academic_class_id, status) "
            "VALUES ('Inactive', :class, 'inactive') RETURNING id"
        ),
        {"class": class_id},
    ).scalar_one()
    integration_session.execute(
        text(
            "INSERT INTO group_memberships(learning_group_id,student_id) VALUES (:g,:s)"
        ),
        {"g": group_id, "s": inactive_id},
    )
    other_class = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=4 AND status='active'")
    ).scalar_one()
    wrong_grade_id = integration_session.execute(
        text(
            "INSERT INTO students(display_name, academic_class_id) "
            "VALUES ('Other grade', :class) RETURNING id"
        ),
        {"class": other_class},
    ).scalar_one()
    integration_session.execute(
        text(
            "INSERT INTO group_memberships(learning_group_id,student_id) VALUES (:g,:s)"
        ),
        {"g": group_id, "s": wrong_grade_id},
    )

    challenge = Challenge(
        learning_group_id=group_id,
        question_id=question_id,
        created_by_user_profile_id=identity,
        challenge_date=date.today(),
        time_zone="Asia/Kolkata",
        closes_at=datetime.now(UTC) + timedelta(days=1),
    )
    integration_session.add(challenge)
    integration_session.flush()
    initial_ids = repository.eligible_student_ids(
        integration_session, group_id=group_id, academic_class_id=class_id
    )
    assert set(initial_ids) == set(student_ids)
    current = ActiveUserProfile(
        profile=UserProfile(
            id=identity, display_name="DC-55 teacher", account_status="active"
        ),
        roles=frozenset({ApplicationRole.TEACHER}),
    )
    context = services._lock_publication_context(
        integration_session, current, group_id=group_id, question_id=question_id
    )
    assert context.group.id == group_id
    assert context.question.id == question_id
    assert {student.id for student in context.eligible_students} == set(student_ids)
    snapshot_at = datetime.now(UTC)
    with pytest.raises(DBAPIError) as unsealed:
        with integration_session.begin_nested():
            services.create_participant_snapshot(
                integration_session,
                challenge=challenge,
                publication_context=context,
                snapshot_at=snapshot_at,
            )
            integration_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert getattr(unsealed.value.orig, "sqlstate", None) == "P0001"
    assert unsealed.value.orig.diag.message_primary == (
        "Challenge participant snapshot requires publication"
    )
    participants = services.create_participant_snapshot(
        integration_session,
        challenge=challenge,
        publication_context=context,
        snapshot_at=snapshot_at,
    )
    assert {row.student_id for row in participants} == set(student_ids)
    assert {row.display_name_snapshot for row in participants} == {
        "Eligible one",
        "Eligible two",
    }
    assert {row.grade_level_snapshot for row in participants} == {3}
    assert {row.snapshot_at for row in participants} == {snapshot_at}

    challenge.status = "published"
    challenge.published_at = datetime.now(UTC)
    integration_session.flush()
    integration_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    with pytest.raises(HTTPException) as repeat_snapshot:
        services.create_participant_snapshot(
            integration_session,
            challenge=challenge,
            publication_context=context,
        )
    assert repeat_snapshot.value.status_code == 409
    assert "already exists" in repeat_snapshot.value.detail
    with pytest.raises(DBAPIError) as update_error:
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "UPDATE challenge_participants "
                    "SET display_name_snapshot='Changed' WHERE challenge_id=:id"
                ),
                {"id": challenge.id},
            )
    assert getattr(update_error.value.orig, "sqlstate", None) == "P0001"
    assert update_error.value.orig.diag.message_primary == (
        "Challenge participant snapshots are immutable"
    )
    with pytest.raises(DBAPIError) as delete_error:
        with integration_session.begin_nested():
            integration_session.execute(
                text("DELETE FROM challenge_participants WHERE challenge_id=:id"),
                {"id": challenge.id},
            )
    assert getattr(delete_error.value.orig, "sqlstate", None) == "P0001"
    assert delete_error.value.orig.diag.message_primary == (
        "Challenge participant snapshots are immutable"
    )
    rls_enabled, anon_select, authenticated_select = integration_session.execute(
        text("""SELECT c.relrowsecurity,
                   has_table_privilege('anon', c.oid, 'SELECT'),
                   has_table_privilege('authenticated', c.oid, 'SELECT')
            FROM pg_class c
            WHERE c.oid = 'public.challenge_participants'::regclass""")
    ).one()
    assert rls_enabled is True
    assert anon_select is False
    assert authenticated_select is False

    empty_challenge = Challenge(
        learning_group_id=group_id,
        question_id=question_id,
        created_by_user_profile_id=identity,
        challenge_date=date.today() + timedelta(days=1),
        time_zone="Asia/Kolkata",
        closes_at=datetime.now(UTC) + timedelta(days=1),
    )
    integration_session.add(empty_challenge)
    integration_session.flush()
    with pytest.raises(DBAPIError) as empty_publication:
        with integration_session.begin_nested():
            integration_session.execute(
                text("""UPDATE challenges
                    SET status='published', published_at=clock_timestamp()
                    WHERE id=:id"""),
                {"id": empty_challenge.id},
            )
            integration_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert getattr(empty_publication.value.orig, "sqlstate", None) == "P0001"
    assert empty_publication.value.orig.diag.message_primary == (
        "Published challenges require a participant snapshot"
    )


def test_deferred_database_guards_require_complete_publication_snapshot(
    integration_session: Session,
) -> None:
    # These checks are also asserted by model/migration metadata validation. The
    # Publication orchestration and outbox atomicity are exercised in the
    # challenge API integration suite.
    constraints = integration_session.execute(
        text("""SELECT tgname, tgdeferrable, tginitdeferred
            FROM pg_trigger WHERE tgrelid='public.challenges'::regclass
            AND NOT tgisinternal AND tgname='trg_challenges_require_participants'""")
    ).one()
    assert constraints.tgdeferrable is True
    assert constraints.tginitdeferred is True
