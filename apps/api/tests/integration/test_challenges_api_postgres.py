"""Guarded PostgreSQL coverage for staff challenge service persistence."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.challenges.schemas import ChallengeCreate
from app.modules.challenges.services import create_challenge
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile

pytestmark = pytest.mark.integration


def test_challenge_create_persists_draft_and_maps_duplicate_conflict(
    integration_session: Session,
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
    request = ChallengeCreate(
        learning_group_id=group_id,
        question_id=question_id,
        challenge_date=datetime.now(UTC).date(),
        closes_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1),
    )

    created = create_challenge(integration_session, current, request)
    assert created.status == "draft"
    assert created.created_by_user_profile_id == identity

    with pytest.raises(HTTPException) as error:
        create_challenge(integration_session, current, request)
    assert error.value.status_code == 409
    assert error.value.detail == "A challenge already exists for this group and date."
