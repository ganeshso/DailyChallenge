"""Question service transaction and catalog eligibility tests."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import sleep
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.modules.questions import repository as question_repository
from app.modules.questions import services
from app.modules.questions.schemas import (
    QuestionCreate,
    QuestionOptionInput,
    QuestionStatusUpdate,
    QuestionUpdate,
)
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile
from tests.integration_support.database import verify_integration_lock

pytestmark = pytest.mark.integration


def test_question_eligibility_rejects_inactive_and_unassociated_catalog_rows(
    integration_session: Session,
) -> None:
    subject_id = integration_session.execute(
        text("INSERT INTO subjects(name,status) VALUES (:name,'active') RETURNING id"),
        {
            "name": f"DC-51 eligibility {uuid4()}",
        },
    ).scalar_one()
    topic_id = integration_session.execute(
        text(
            "INSERT INTO topics(subject_id,name) "
            "VALUES (:id,'Eligibility') RETURNING id"
        ),
        {"id": subject_id},
    ).scalar_one()
    class_three = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3")
    ).scalar_one()
    class_four = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=4")
    ).scalar_one()

    with pytest.raises(HTTPException) as error:
        question_repository.lock_catalog_eligibility(
            integration_session, topic_id, class_three
        )
    assert error.value.status_code == 422

    integration_session.execute(
        text(
            "INSERT INTO topic_academic_classes(topic_id,academic_class_id) "
            "VALUES (:topic,:class)"
        ),
        {"topic": topic_id, "class": class_three},
    )
    integration_session.execute(
        text("UPDATE topics SET status='inactive' WHERE id=:id"), {"id": topic_id}
    )
    with pytest.raises(HTTPException) as error:
        question_repository.lock_catalog_eligibility(
            integration_session, topic_id, class_three
        )
    assert error.value.status_code == 422

    integration_session.execute(
        text("UPDATE topics SET status='active' WHERE id=:id"), {"id": topic_id}
    )
    integration_session.execute(
        text("UPDATE subjects SET status='inactive' WHERE id=:id"),
        {"id": subject_id},
    )
    with pytest.raises(HTTPException) as error:
        question_repository.lock_catalog_eligibility(
            integration_session, topic_id, class_three
        )
    assert error.value.status_code == 422

    integration_session.execute(
        text("UPDATE subjects SET status='active' WHERE id=:id"),
        {"id": subject_id},
    )
    with pytest.raises(HTTPException) as error:
        question_repository.lock_catalog_eligibility(
            integration_session, topic_id, class_four
        )
    assert error.value.status_code == 422

    inactive_class = integration_session.execute(
        text(
            "INSERT INTO academic_classes(grade_level,status) "
            "VALUES (1,'inactive') RETURNING id"
        )
    ).scalar_one()
    integration_session.execute(
        text(
            "INSERT INTO topic_academic_classes(topic_id,academic_class_id) "
            "VALUES (:topic,:class)"
        ),
        {"topic": topic_id, "class": inactive_class},
    )
    with pytest.raises(HTTPException) as error:
        question_repository.lock_catalog_eligibility(
            integration_session, topic_id, inactive_class
        )
    assert error.value.status_code == 422


def test_question_service_commits_remain_inside_outer_rollback(
    migrated_integration_engine: Engine,
    integration_lock,
) -> None:
    """Service commits use savepoints so test publication cannot persist."""
    identity = uuid4()
    subject_name = f"DC-51 rollback {identity}"
    connection = migrated_integration_engine.connect()
    outer = connection.begin()
    try:
        verify_integration_lock(integration_lock)
        connection.execute(
            text("INSERT INTO subjects(name) VALUES (:name)"),
            {"name": subject_name},
        )
        subject_id = connection.execute(
            text("SELECT id FROM subjects WHERE name=:name"), {"name": subject_name}
        ).scalar_one()
        topic_id = connection.execute(
            text(
                "INSERT INTO topics(subject_id,name) "
                "VALUES (:id,'Question test') RETURNING id"
            ),
            {"id": subject_id},
        ).scalar_one()
        class_id = connection.execute(
            text("SELECT id FROM academic_classes WHERE grade_level=3")
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO topic_academic_classes(topic_id,academic_class_id) "
                "VALUES (:topic,:class)"
            ),
            {"topic": topic_id, "class": class_id},
        )
        connection.execute(
            text("""
                INSERT INTO auth.users
                    (id, aud, role, email, raw_app_meta_data, raw_user_meta_data,
                     created_at, updated_at, is_anonymous)
                VALUES (:id, 'authenticated', 'authenticated', :email,
                        CAST('{}' AS jsonb), CAST('{}' AS jsonb), now(), now(), false)
            """),
            {"id": identity, "email": f"dc51-{identity}@example.test"},
        )
        connection.execute(
            text(
                "INSERT INTO user_profiles(id,display_name) "
                "VALUES (:id,'DC-51 Teacher')"
            ),
            {"id": identity},
        )
        current = ActiveUserProfile(
            profile=UserProfile(
                id=identity, display_name="DC-51 Teacher", account_status="active"
            ),
            roles=frozenset({ApplicationRole.TEACHER}),
        )

        with Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
        ) as session:
            created = services.create_question(
                session,
                current,
                QuestionCreate(
                    topic_id=topic_id,
                    academic_class_id=class_id,
                    question_text="  Which is even?  ",
                    difficulty="easy",
                ),
            )
            assert created.status == "draft"
            assert created.created_by_user_profile_id == identity
            assert created.options == []

            edited = services.update_question(
                session,
                current,
                created.id,
                QuestionUpdate(
                    options=[
                        QuestionOptionInput(
                            option_text="2", display_order=1, is_correct=True
                        ),
                        QuestionOptionInput(option_text="3", display_order=2),
                    ]
                ),
            )
            assert len(edited.options) == 2
            reviewed = services.update_question_status(
                session,
                current,
                created.id,
                QuestionStatusUpdate(status="in_review"),
            )
            assert reviewed.status == "in_review"
            reviewed = services.update_question(
                session,
                current,
                created.id,
                QuestionUpdate(
                    options=[
                        QuestionOptionInput(
                            option_text="Two", display_order=1, is_correct=True
                        ),
                        QuestionOptionInput(option_text="Three", display_order=2),
                    ]
                ),
            )
            assert reviewed.status == "in_review"
            published = services.update_question_status(
                session,
                current,
                created.id,
                QuestionStatusUpdate(status="published"),
            )
            assert published.status == "published"
            assert sum(option.is_correct for option in published.options) == 1
            session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            assert (
                session.scalar(
                    text("SELECT status FROM questions WHERE id=:id"),
                    {"id": created.id},
                )
                == "published"
            )

            with pytest.raises(HTTPException) as error:
                services.update_question(
                    session,
                    current,
                    created.id,
                    QuestionUpdate(question_text="Published edits are rejected"),
                )
            assert error.value.status_code == 409
            assert outer.is_active

        outer.rollback()
    finally:
        if outer.is_active:
            outer.rollback()
        connection.close()

    with migrated_integration_engine.connect() as verify:
        assert (
            verify.execute(
                text("SELECT count(*) FROM subjects WHERE name=:name"),
                {"name": subject_name},
            ).scalar_one()
            == 0
        )
        assert (
            verify.execute(
                text("SELECT count(*) FROM auth.users WHERE id=:id"), {"id": identity}
            ).scalar_one()
            == 0
        )


def test_question_creation_serializes_with_class_deactivation(
    migrated_integration_engine: Engine,
    integration_lock,
) -> None:
    """A concurrent class deactivation cannot race an eligibility check."""
    token = uuid4()
    class_id = subject_id = topic_id = None
    with migrated_integration_engine.begin() as connection:
        verify_integration_lock(integration_lock)
        class_id = connection.execute(
            text("INSERT INTO academic_classes(grade_level) VALUES (1) RETURNING id")
        ).scalar_one()
        subject_id = connection.execute(
            text("INSERT INTO subjects(name) VALUES (:name) RETURNING id"),
            {"name": f"DC-51 lock {token}"},
        ).scalar_one()
        topic_id = connection.execute(
            text(
                "INSERT INTO topics(subject_id,name) "
                "VALUES (:id,'Lock test') RETURNING id"
            ),
            {"id": subject_id},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO topic_academic_classes(topic_id,academic_class_id) "
                "VALUES (:topic,:class)"
            ),
            {"topic": topic_id, "class": class_id},
        )

    lock_held = Event()
    release_deactivation = Event()

    def deactivate_class() -> None:
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text("UPDATE academic_classes SET status='inactive' WHERE id=:id"),
                {"id": class_id},
            )
            lock_held.set()
            release_deactivation.wait(timeout=3)

    current = ActiveUserProfile(
        profile=UserProfile(
            id=uuid4(), display_name="Concurrent Teacher", account_status="active"
        ),
        roles=frozenset({ApplicationRole.TEACHER}),
    )

    def create_question() -> None:
        with Session(migrated_integration_engine) as session:
            services.create_question(
                session,
                current,
                QuestionCreate(
                    topic_id=topic_id,
                    academic_class_id=class_id,
                    question_text="Concurrent eligibility?",
                    difficulty="easy",
                ),
            )

    try:
        verify_integration_lock(integration_lock)
        with ThreadPoolExecutor(max_workers=2) as executor:
            deactivation = executor.submit(deactivate_class)
            assert lock_held.wait(timeout=3)
            creation = executor.submit(create_question)
            sleep(0.1)
            release_deactivation.set()
            deactivation.result(timeout=5)
            with pytest.raises(HTTPException) as error:
                creation.result(timeout=5)
        assert error.value.status_code == 422
        with migrated_integration_engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT count(*) FROM questions WHERE topic_id=:id"),
                    {"id": topic_id},
                ).scalar_one()
                == 0
            )
    finally:
        release_deactivation.set()
        with migrated_integration_engine.begin() as connection:
            if topic_id is not None:
                connection.execute(
                    text("DELETE FROM topic_academic_classes WHERE topic_id=:id"),
                    {"id": topic_id},
                )
                connection.execute(
                    text("DELETE FROM topics WHERE id=:id"), {"id": topic_id}
                )
            if subject_id is not None:
                connection.execute(
                    text("DELETE FROM subjects WHERE id=:id"), {"id": subject_id}
                )
            if class_id is not None:
                connection.execute(
                    text("DELETE FROM academic_classes WHERE id=:id"),
                    {"id": class_id},
                )
