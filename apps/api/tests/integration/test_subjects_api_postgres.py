"""Guarded PostgreSQL service checks for DC-49 catalog lifecycle behavior."""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.modules.subjects import repository
from app.modules.subjects.schemas import (
    SubjectCreate,
    SubjectUpdate,
    TopicCreate,
    TopicUpdate,
)
from app.modules.subjects.services import (
    create_subject,
    create_topic,
    list_topics,
    update_subject,
    update_topic,
)
from tests.integration_support.database import (
    run_cleanup_preserving_failure,
    verify_integration_lock,
)

pytestmark = pytest.mark.integration


def test_subject_topic_service_lifecycle_and_atomic_class_associations(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_lock,
) -> None:
    """Service writes preserve associations and enforce catalog lifecycle rules."""
    token = uuid4().hex
    class_ids: list[UUID] = []
    subject_ids: list[UUID] = []
    try:
        existing_grades = set(
            integration_session.execute(
                text("SELECT grade_level FROM academic_classes")
            ).scalars()
        )
        available_grades = [
            grade for grade in range(1, 13) if grade not in existing_grades
        ]
        assert len(available_grades) >= 3
        for grade_level, class_status in zip(
            available_grades[:3], ("active", "active", "inactive"), strict=True
        ):
            class_ids.append(
                integration_session.execute(
                    text(
                        "INSERT INTO academic_classes (grade_level, status) "
                        "VALUES (:grade_level, :status) RETURNING id"
                    ),
                    {"grade_level": grade_level, "status": class_status},
                ).scalar_one()
            )
        first_grade, second_grade, inactive_grade = class_ids
        subject = create_subject(
            integration_session, SubjectCreate(name=f"DC-49 {token}")
        )
        subject_ids.append(subject.id)
        inactive_subject = create_subject(
            integration_session,
            SubjectCreate(name=f"DC-49 inactive {token}", status="inactive"),
        )
        subject_ids.append(inactive_subject.id)

        topic = create_topic(
            integration_session,
            TopicCreate(
                subject_id=subject.id,
                name="  Topic A  ",
                academic_class_ids=[first_grade],
            ),
        )
        assert topic.name == "Topic A"
        assert topic.academic_class_ids == [first_grade]

        integration_session.execute(
            text("UPDATE academic_classes SET status='inactive' WHERE id=:id"),
            {"id": first_grade},
        )
        # Omitted applicability is unchanged. Explicit replacement is atomic.
        unchanged = update_topic(
            integration_session, topic.id, TopicUpdate(name="Renamed")
        )
        assert unchanged.academic_class_ids == [first_grade]
        assert (
            list_topics(
                integration_session,
                subject_id=subject.id,
                academic_class_id=first_grade,
            )
            == []
        )
        replaced = update_topic(
            integration_session,
            topic.id,
            TopicUpdate(academic_class_ids=[second_grade]),
        )
        assert replaced.academic_class_ids == [second_grade]

        assert [
            item.id
            for item in list_topics(
                integration_session,
                subject_id=subject.id,
                academic_class_id=second_grade,
            )
        ] == [topic.id]
        assert (
            list_topics(
                integration_session,
                subject_id=subject.id,
                academic_class_id=first_grade,
            )
            == []
        )

        with pytest.raises(HTTPException) as inactive_class:
            update_topic(
                integration_session,
                topic.id,
                TopicUpdate(academic_class_ids=[inactive_grade]),
            )
        assert inactive_class.value.status_code == 422

        with pytest.raises(HTTPException) as deactivate:
            update_subject(
                integration_session, subject.id, SubjectUpdate(status="inactive")
            )
        assert deactivate.value.status_code == 409

        with pytest.raises(HTTPException) as inactive_parent:
            create_topic(
                integration_session,
                TopicCreate(subject_id=inactive_subject.id, name="Active child"),
            )
        assert inactive_parent.value.status_code == 409

        inactive_topic = create_topic(
            integration_session,
            TopicCreate(
                subject_id=inactive_subject.id,
                name="Inactive child",
                status="inactive",
            ),
        )
        with pytest.raises(HTTPException) as reactivation:
            update_topic(
                integration_session,
                inactive_topic.id,
                TopicUpdate(status="active"),
            )
        assert reactivation.value.status_code == 409
    finally:
        integration_session.rollback()

        def cleanup() -> None:
            verify_integration_lock(integration_lock)
            with migrated_integration_engine.begin() as connection:
                for subject_id in subject_ids:
                    connection.execute(
                        text(
                            "DELETE FROM topic_academic_classes "
                            "WHERE topic_id IN "
                            "(SELECT id FROM topics WHERE subject_id=:subject_id)"
                        ),
                        {"subject_id": subject_id},
                    )
                    connection.execute(
                        text("DELETE FROM topics WHERE subject_id=:subject_id"),
                        {"subject_id": subject_id},
                    )
                    connection.execute(
                        text("DELETE FROM subjects WHERE id=:subject_id"),
                        {"subject_id": subject_id},
                    )
                for class_id in class_ids:
                    connection.execute(
                        text("DELETE FROM academic_classes WHERE id=:id"),
                        {"id": class_id},
                    )

        run_cleanup_preserving_failure(cleanup)


def test_subject_deactivation_serializes_topic_creation_and_reactivation(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_lock,
) -> None:
    """A subject lock prevents a concurrent active child from appearing."""
    token = uuid4().hex
    created_subject_id: UUID | None = None
    reactivated_subject_id: UUID | None = None
    factory = sessionmaker(bind=migrated_integration_engine, class_=Session)
    try:
        created_subject = create_subject(
            integration_session, SubjectCreate(name=f"DC-49 create race {token}")
        )
        created_subject_id = created_subject.id
        reactivated_subject = create_subject(
            integration_session,
            SubjectCreate(name=f"DC-49 reactivate race {token}"),
        )
        reactivated_subject_id = reactivated_subject.id
        inactive_topic = create_topic(
            integration_session,
            TopicCreate(
                subject_id=reactivated_subject.id,
                name="Inactive during race",
                status="inactive",
            ),
        )

        def start_create(started: Event) -> int:
            started.set()
            with factory() as session:
                try:
                    create_topic(
                        session,
                        TopicCreate(
                            subject_id=created_subject.id, name="Concurrent child"
                        ),
                    )
                    return 201
                except HTTPException as error:
                    return error.status_code

        started = Event()
        with factory() as lock_holder:
            assert (
                repository.get_subject(lock_holder, created_subject.id, for_update=True)
                is not None
            )
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(start_create, started)
                assert started.wait(timeout=2)
                time.sleep(0.05)
                update_subject(
                    lock_holder,
                    created_subject.id,
                    SubjectUpdate(status="inactive"),
                )
                assert future.result(timeout=5) == 409

        def start_reactivation(started: Event) -> int:
            started.set()
            with factory() as session:
                try:
                    update_topic(
                        session,
                        inactive_topic.id,
                        TopicUpdate(status="active"),
                    )
                    return 200
                except HTTPException as error:
                    return error.status_code

        started = Event()
        with factory() as lock_holder:
            assert (
                repository.get_subject(
                    lock_holder, reactivated_subject.id, for_update=True
                )
                is not None
            )
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(start_reactivation, started)
                assert started.wait(timeout=2)
                time.sleep(0.05)
                update_subject(
                    lock_holder,
                    reactivated_subject.id,
                    SubjectUpdate(status="inactive"),
                )
                assert future.result(timeout=5) == 409
    finally:
        integration_session.rollback()

        def cleanup() -> None:
            verify_integration_lock(integration_lock)
            with migrated_integration_engine.begin() as connection:
                subject_ids = [
                    value
                    for value in (created_subject_id, reactivated_subject_id)
                    if value is not None
                ]
                for subject_id in subject_ids:
                    connection.execute(
                        text(
                            "DELETE FROM topic_academic_classes "
                            "WHERE topic_id IN "
                            "(SELECT id FROM topics WHERE subject_id=:subject_id)"
                        ),
                        {"subject_id": subject_id},
                    )
                    connection.execute(
                        text("DELETE FROM topics WHERE subject_id=:subject_id"),
                        {"subject_id": subject_id},
                    )
                    connection.execute(
                        text("DELETE FROM subjects WHERE id=:subject_id"),
                        {"subject_id": subject_id},
                    )

        run_cleanup_preserving_failure(cleanup)
