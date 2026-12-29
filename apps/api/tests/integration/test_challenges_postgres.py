"""Database lifecycle and access rules for daily challenge persistence."""

from datetime import date, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.integration_support.database import require_permission_denied

pytestmark = pytest.mark.integration


def rejected(
    session: Session,
    sql: str,
    values: dict,
    *,
    sqlstate: str,
    message: str | None = None,
    constraint: str | None = None,
) -> None:
    try:
        with session.begin_nested():
            session.execute(text(sql), values)
    except DBAPIError as error:
        original = error.orig
        assert getattr(original, "sqlstate", None) == sqlstate
        diagnostic = getattr(original, "diag", None)
        if message is not None:
            assert getattr(diagnostic, "message_primary", None) == message
        if constraint is not None:
            assert getattr(diagnostic, "constraint_name", None) == constraint
        return
    raise AssertionError("Expected database operation to be rejected")


def test_participation_policy_checks_reject_null_settings_and_partial_counts(
    integration_session: Session, profile_identity
) -> None:
    group = integration_session.execute(
        text(
            "INSERT INTO learning_groups(name,owner_user_profile_id) "
            "VALUES (:name,:owner) RETURNING id"
        ),
        {"name": f"DC78 null check {uuid4()}", "owner": profile_identity},
    ).scalar_one()
    challenge_id = integration_session.execute(
        text(
            "INSERT INTO challenges(learning_group_id,question_id,"
            "created_by_user_profile_id,challenge_date,time_zone,closes_at) "
            "SELECT :group,id,:creator,current_date,'Asia/Kolkata', "
            "now()+interval '1 day' "
            "FROM questions WHERE status='published' LIMIT 1 RETURNING id"
        ),
        {"group": group, "creator": profile_identity},
    ).scalar_one()
    integration_session.execute(
        text(
            "UPDATE challenges SET lifecycle_policy_version='participation-v1',"
            "poll_duration_minutes=240,answer_revision_minutes=5,"
            "participation_threshold_percent=60,"
            "participation_evaluation_delay_minutes=60,"
            "private_explanation_delay_minutes=60,"
            "early_completion_threshold_percent=100 WHERE id=:id"
        ),
        {"id": challenge_id},
    )
    setting_names = (
        "poll_duration_minutes",
        "answer_revision_minutes",
        "participation_threshold_percent",
        "participation_evaluation_delay_minutes",
        "private_explanation_delay_minutes",
        "early_completion_threshold_percent",
    )
    for setting_name in setting_names:
        rejected(
            integration_session,
            f"UPDATE challenges SET {setting_name}=NULL WHERE id=:id",
            {"id": challenge_id},
            sqlstate="23514",
            constraint="ck_challenges_lifecycle_settings",
        )
    rejected(
        integration_session,
        "UPDATE challenges SET status='published',published_at=now(),"
        "closes_at=now()+interval '240 minutes' WHERE id=:id",
        {"id": challenge_id},
        sqlstate="23514",
        constraint="ck_challenges_lifecycle_policy_snapshot",
    )
    legacy_challenge_id = integration_session.execute(
        text(
            "INSERT INTO challenges(learning_group_id,question_id,"
            "created_by_user_profile_id,challenge_date,time_zone,closes_at) "
            "SELECT :group,id,:creator,current_date + 1,'Asia/Kolkata', "
            "now()+interval '1 day' FROM questions WHERE status='published' "
            "LIMIT 1 RETURNING id"
        ),
        {"group": group, "creator": profile_identity},
    ).scalar_one()
    rejected(
        integration_session,
        "UPDATE challenges SET eligible_participant_count=2,"
        "participation_required_count=NULL,early_completion_required_count=2 "
        "WHERE id=:id",
        {"id": legacy_challenge_id},
        sqlstate="23514",
        constraint="ck_challenges_participation_counts",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET eligible_participant_count=2,"
        "participation_required_count=0,early_completion_required_count=2 "
        "WHERE id=:id",
        {"id": legacy_challenge_id},
        sqlstate="23514",
        constraint="ck_challenges_participation_counts",
    )


def test_challenge_constraints_lifecycle_and_access(
    integration_session: Session, profile_identity
) -> None:
    group = integration_session.execute(
        text(
            "INSERT INTO learning_groups(name,owner_user_profile_id) "
            "VALUES ('Challenge test',:owner) RETURNING id"
        ),
        {"owner": profile_identity},
    ).scalar_one()
    subject = integration_session.execute(
        text("INSERT INTO subjects(name) VALUES (:name) RETURNING id"),
        {"name": f"Challenge {uuid4()}"},
    ).scalar_one()
    topic = integration_session.execute(
        text(
            "INSERT INTO topics(subject_id,name) VALUES (:subject,'Topic') RETURNING id"
        ),
        {"subject": subject},
    ).scalar_one()
    grade = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3")
    ).scalar_one()
    question = integration_session.execute(
        text(
            "INSERT INTO questions(topic_id,academic_class_id,question_text,"
            "difficulty,status) "
            "VALUES (:topic,:grade,'Challenge question','easy','draft') RETURNING id"
        ),
        {"topic": topic, "grade": grade},
    ).scalar_one()
    integration_session.execute(
        text(
            "INSERT INTO question_options(question_id,option_text,display_order,"
            "is_correct) "
            "VALUES (:question,'Correct',1,true),(:question,'Other',2,false)"
        ),
        {"question": question},
    )
    integration_session.execute(
        text("UPDATE questions SET status='in_review' WHERE id=:id"), {"id": question}
    )
    integration_session.execute(
        text("UPDATE questions SET status='published' WHERE id=:id"),
        {"id": question},
    )
    now = integration_session.execute(text("SELECT now()")).scalar_one()
    challenge = integration_session.execute(
        text(
            "INSERT INTO challenges(learning_group_id,question_id,"
            "created_by_user_profile_id,challenge_date,time_zone,closes_at) "
            "VALUES (:group,:question,:creator,:day,"
            ":zone,:deadline) RETURNING id"
        ),
        {
            "group": group,
            "question": question,
            "creator": profile_identity,
            "day": date.today(),
            "zone": "Asia/Kolkata",
            "deadline": now + timedelta(days=1),
        },
    ).scalar_one()
    rejected(
        integration_session,
        "INSERT INTO challenges(learning_group_id,question_id,"
        "created_by_user_profile_id,challenge_date,time_zone,closes_at,status) "
        "VALUES (:group,:question,:creator,:day,:zone,:deadline,'ready')",
        {
            "group": group,
            "question": question,
            "creator": profile_identity,
            "day": date.today() + timedelta(days=1),
            "zone": "Asia/Kolkata",
            "deadline": now + timedelta(days=1),
        },
        sqlstate="P0001",
        message="Challenges must be created as drafts",
    )
    rejected(
        integration_session,
        "INSERT INTO challenges(learning_group_id,question_id,"
        "created_by_user_profile_id,challenge_date,time_zone,closes_at,published_at) "
        "VALUES (:group,:question,:creator,:day,:zone,:deadline,:published)",
        {
            "group": group,
            "question": question,
            "creator": profile_identity,
            "day": date.today() + timedelta(days=1),
            "zone": "Asia/Kolkata",
            "deadline": now + timedelta(days=1),
            "published": now,
        },
        sqlstate="P0001",
        message="Challenges must be created as drafts",
    )
    rejected(
        integration_session,
        "INSERT INTO challenges(learning_group_id,question_id,"
        "created_by_user_profile_id,challenge_date,time_zone,closes_at) "
        "VALUES (:group,:question,:creator,:day,"
        ":zone,:deadline)",
        {
            "group": group,
            "question": question,
            "creator": profile_identity,
            "day": date.today(),
            "zone": "Asia/Kolkata",
            "deadline": now + timedelta(days=1),
        },
        sqlstate="23505",
        constraint="uq_challenges_group_date",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed' WHERE id=:id",
        {"id": challenge},
        sqlstate="P0001",
        message="Invalid challenge lifecycle transition",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET created_by_user_profile_id=:id WHERE id=:challenge",
        {"challenge": challenge, "id": uuid4()},
        sqlstate="P0001",
        message="Challenge identity and creator are immutable",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET time_zone=' ' WHERE id=:id",
        {"id": challenge},
        sqlstate="23514",
        constraint="ck_challenges_timezone_nonblank",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='published',published_at=:published WHERE id=:id",
        {"id": challenge, "published": now + timedelta(days=2)},
        sqlstate="23514",
        constraint="ck_challenges_lifecycle_timestamps",
    )

    published = now + timedelta(hours=1)
    integration_session.execute(
        text(
            "UPDATE challenges SET status='published',published_at=:published "
            "WHERE id=:id"
        ),
        {"id": challenge, "published": published},
    )
    rejected(
        integration_session,
        "UPDATE challenges SET question_id=:question WHERE id=:id",
        {"id": challenge, "question": uuid4()},
        sqlstate="P0001",
        message="Published challenges can only be closed",
    )
    close_at = published + timedelta(minutes=1)
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed',closed_at=:closed_at,"
        "question_id=:question WHERE id=:id",
        {"id": challenge, "closed_at": close_at, "question": uuid4()},
        sqlstate="P0001",
        message="Published challenge content is immutable",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed',closed_at=:closed_at,"
        "learning_group_id=:group WHERE id=:id",
        {"id": challenge, "closed_at": close_at, "group": uuid4()},
        sqlstate="P0001",
        message="Published challenge content is immutable",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed',closed_at=:closed_at,"
        "challenge_date=challenge_date + 1 WHERE id=:id",
        {"id": challenge, "closed_at": close_at},
        sqlstate="P0001",
        message="Published challenge content is immutable",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed',closed_at=:closed_at,"
        "time_zone='Pacific/Auckland' WHERE id=:id",
        {"id": challenge, "closed_at": close_at},
        sqlstate="P0001",
        message="Published challenge content is immutable",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed',closed_at=:closed_at,"
        "closes_at=:deadline WHERE id=:id",
        {
            "id": challenge,
            "closed_at": close_at,
            "deadline": now + timedelta(days=2),
        },
        sqlstate="P0001",
        message="Published challenge content is immutable",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed',closed_at=:closed_at,"
        "published_at=published_at + interval '1 minute' WHERE id=:id",
        {"id": challenge, "closed_at": close_at},
        sqlstate="P0001",
        message="Published challenge content is immutable",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed',closed_at=:closed_at,id=:new_id "
        "WHERE id=:id",
        {"id": challenge, "new_id": uuid4(), "closed_at": close_at},
        sqlstate="P0001",
        message="Challenge identity and creator are immutable",
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed',closed_at=:closed_at,"
        "created_by_user_profile_id=:creator WHERE id=:id",
        {"id": challenge, "creator": uuid4(), "closed_at": close_at},
        sqlstate="P0001",
        message="Challenge identity and creator are immutable",
    )
    closed = published - timedelta(minutes=1)
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed',closed_at=:closed WHERE id=:id",
        {"id": challenge, "closed": closed},
        sqlstate="23514",
        constraint="ck_challenges_lifecycle_timestamps",
    )
    protected_before_close = integration_session.execute(
        text(
            "SELECT learning_group_id,question_id,created_by_user_profile_id,"
            "challenge_date,time_zone,closes_at,published_at "
            "FROM challenges WHERE id=:id"
        ),
        {"id": challenge},
    ).one()
    integration_session.execute(
        text("UPDATE challenges SET status='closed',closed_at=:closed_at WHERE id=:id"),
        {"id": challenge, "closed_at": close_at},
    )
    protected_after_close = integration_session.execute(
        text(
            "SELECT learning_group_id,question_id,created_by_user_profile_id,"
            "challenge_date,time_zone,closes_at,published_at "
            "FROM challenges WHERE id=:id"
        ),
        {"id": challenge},
    ).one()
    assert protected_after_close == protected_before_close
    assert (
        integration_session.execute(
            text("SELECT closed_at FROM challenges WHERE id=:id"), {"id": challenge}
        ).scalar_one()
        == close_at
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='published' WHERE id=:id",
        {"id": challenge},
        sqlstate="P0001",
        message="Closed and cancelled challenges are terminal",
    )
    rejected(
        integration_session,
        "DELETE FROM challenges WHERE id=:id",
        {"id": challenge},
        sqlstate="P0001",
        message="Challenge deletion is not allowed",
    )

    cancelled = integration_session.execute(
        text(
            "INSERT INTO challenges(learning_group_id,question_id,"
            "created_by_user_profile_id,challenge_date,time_zone,closes_at) "
            "VALUES (:group,:question,:creator,:day,:zone,:deadline) RETURNING id"
        ),
        {
            "group": group,
            "question": question,
            "creator": profile_identity,
            "day": date.today() + timedelta(days=1),
            "zone": "Asia/Kolkata",
            "deadline": now + timedelta(days=2),
        },
    ).scalar_one()
    integration_session.execute(
        text("UPDATE challenges SET status='cancelled' WHERE id=:id"),
        {"id": cancelled},
    )
    assert (
        integration_session.execute(
            text("SELECT status FROM challenges WHERE id=:id"), {"id": cancelled}
        ).scalar_one()
        == "cancelled"
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='draft' WHERE id=:id",
        {"id": cancelled},
        sqlstate="P0001",
        message="Closed and cancelled challenges are terminal",
    )

    audit = integration_session.execute(
        text("SELECT created_at,updated_at FROM challenges WHERE id=:id"),
        {"id": challenge},
    ).one()
    assert audit.created_at is not None and audit.updated_at is not None
    assert audit.updated_at >= audit.created_at
    integration_session.execute(
        text("UPDATE questions SET status='archived' WHERE id=:id"),
        {"id": question},
    )
    assert (
        integration_session.execute(
            text("SELECT question_id FROM challenges WHERE id=:id"), {"id": challenge}
        ).scalar_one()
        == question
    )
    security = integration_session.execute(
        text(
            "SELECT relrowsecurity,(SELECT count(*) FROM pg_policies "
            "WHERE schemaname='public' AND tablename='challenges') AS policies "
            "FROM pg_class WHERE oid='public.challenges'::regclass"
        )
    ).one()
    assert security.relrowsecurity is True
    assert security.policies == 0
    for role in ("anon", "authenticated"):
        try:
            with integration_session.begin_nested():
                integration_session.execute(text(f"SET LOCAL ROLE {role}"))
                integration_session.execute(text("SELECT * FROM public.challenges"))
        except DBAPIError as error:
            require_permission_denied(error)
        else:
            raise AssertionError(f"{role} unexpectedly read challenges")
        finally:
            integration_session.execute(text("RESET ROLE"))
