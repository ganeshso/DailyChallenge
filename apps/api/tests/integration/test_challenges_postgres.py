"""Database lifecycle and access rules for daily challenge persistence."""

from datetime import date, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.integration_support.database import require_permission_denied

pytestmark = pytest.mark.integration


def rejected(session: Session, sql: str, values: dict) -> None:
    try:
        with session.begin_nested():
            session.execute(text(sql), values)
    except DBAPIError:
        return
    raise AssertionError("Expected database operation to be rejected")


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
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed' WHERE id=:id",
        {"id": challenge},
    )
    rejected(
        integration_session,
        "UPDATE challenges SET created_by_user_profile_id=:id WHERE id=:challenge",
        {"challenge": challenge, "id": uuid4()},
    )
    rejected(
        integration_session,
        "UPDATE challenges SET time_zone=' ' WHERE id=:id",
        {"id": challenge},
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='published',published_at=:published WHERE id=:id",
        {"id": challenge, "published": now + timedelta(days=2)},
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
    )
    rejected(
        integration_session,
        "UPDATE challenges SET closes_at=:deadline WHERE id=:id",
        {"id": challenge, "deadline": now + timedelta(days=2)},
    )
    closed = published - timedelta(minutes=1)
    rejected(
        integration_session,
        "UPDATE challenges SET status='closed',closed_at=:closed WHERE id=:id",
        {"id": challenge, "closed": closed},
    )
    closed = published + timedelta(minutes=1)
    integration_session.execute(
        text("UPDATE challenges SET status='closed',closed_at=:closed WHERE id=:id"),
        {"id": challenge, "closed": closed},
    )
    rejected(
        integration_session,
        "UPDATE challenges SET status='published' WHERE id=:id",
        {"id": challenge},
    )
    rejected(
        integration_session, "DELETE FROM challenges WHERE id=:id", {"id": challenge}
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
