"""Database-enforced question lifecycle and option integrity checks."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import sleep
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.integration_support.database import (
    IntegrationTarget,
    require_permission_denied,
    run_alembic,
    verify_integration_lock,
)

pytestmark = pytest.mark.integration


def assert_rejected(session: Session, statement: str, parameters: dict) -> None:
    """Require a PostgreSQL error without aborting the outer transaction."""
    try:
        with session.begin_nested():
            session.execute(text(statement), parameters)
            raise AssertionError("PostgreSQL accepted an operation that must fail.")
    except DBAPIError:
        return


def _new_topic(session: Session, token: UUID) -> tuple[UUID, UUID]:
    subject = session.execute(
        text("INSERT INTO subjects(name) VALUES (:name) RETURNING id"),
        {"name": f"DC-50 {token}"},
    ).scalar_one()
    topic = session.execute(
        text(
            "INSERT INTO topics(subject_id,name) VALUES (:id,'Synthetic') RETURNING id"
        ),
        {"id": subject},
    ).scalar_one()
    return subject, topic


def _cleanup_topic(engine: Engine, subject: UUID, topic: UUID) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM questions WHERE topic_id=:id"), {"id": topic}
        )
        connection.execute(text("DELETE FROM topics WHERE id=:id"), {"id": topic})
        connection.execute(text("DELETE FROM subjects WHERE id=:id"), {"id": subject})


def _new_question(
    session: Session,
    topic: UUID,
    academic_class: UUID,
    status: str = "draft",
    text_value: str = "Synthetic question",
) -> UUID:
    return session.execute(
        text("""
            INSERT INTO questions(topic_id, academic_class_id, question_text,
                                  difficulty, status)
            VALUES (:topic, :class_id, :body, 'easy', :status) RETURNING id
        """),
        {
            "topic": topic,
            "class_id": academic_class,
            "body": text_value,
            "status": status,
        },
    ).scalar_one()


def _new_option(
    session: Session, question: UUID, order: int, correct: bool = False
) -> UUID:
    return session.execute(
        text("""
            INSERT INTO question_options(
                question_id, option_text, display_order, is_correct
            )
            VALUES (:question, :body, :ordering, :correct) RETURNING id
        """),
        {
            "question": question,
            "body": f"Choice {order}",
            "ordering": order,
            "correct": correct,
        },
    ).scalar_one()


def test_dc50_migration_persists_and_alembic_check_is_clean(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_target: IntegrationTarget,
    integration_lock,
) -> None:
    from alembic.migration import MigrationContext

    from alembic import command

    assert (
        MigrationContext.configure(
            integration_session.connection()
        ).get_current_revision()
        == "0023_final_group_explanation_handoff"
    )
    verify_integration_lock(integration_lock)
    with migrated_integration_engine.connect() as connection:
        run_alembic(
            connection, integration_target, lambda config: command.check(config)
        )


def test_question_constraints_lifecycle_and_draft_cascade(
    integration_session: Session,
    migrated_integration_engine: Engine,
) -> None:
    subject_id, topic_id = _new_topic(integration_session, uuid4())
    class_id = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3")
    ).scalar_one()
    question_id = _new_question(integration_session, topic_id, class_id)

    try:
        # Drafts may be assembled incrementally, including with no options.
        _new_option(integration_session, question_id, 1, True)
        integration_session.commit()

        for sql, params in (
            (
                "INSERT INTO questions(topic_id,academic_class_id,question_text,difficulty) VALUES (:topic,:class,'x','impossible')",  # noqa: E501
                {"topic": topic_id, "class": class_id},
            ),
            (
                "INSERT INTO questions(topic_id,academic_class_id,question_text,difficulty) VALUES (:topic,:class,' ','easy')",  # noqa: E501
                {"topic": topic_id, "class": class_id},
            ),
            (
                "INSERT INTO questions(topic_id,academic_class_id,question_text,difficulty,status) VALUES (:topic,:class,'bad status','easy','ready')",  # noqa: E501
                {"topic": topic_id, "class": class_id},
            ),
            (
                "INSERT INTO questions(topic_id,academic_class_id,question_text,difficulty) VALUES (:topic,:class,'x','easy')",  # noqa: E501
                {"topic": uuid4(), "class": class_id},
            ),
            (
                "INSERT INTO questions(topic_id,academic_class_id,question_text,difficulty) VALUES (:topic,:class,'x','easy')",  # noqa: E501
                {"topic": topic_id, "class": uuid4()},
            ),
            (
                "INSERT INTO questions(topic_id,academic_class_id,question_text,difficulty,created_by_user_profile_id) VALUES (:topic,:class,'x','easy',:author)",  # noqa: E501
                {"topic": topic_id, "class": class_id, "author": uuid4()},
            ),
            (
                "INSERT INTO question_options(question_id,option_text,display_order) VALUES (:id,' ',2)",  # noqa: E501
                {"id": question_id},
            ),
            (
                "INSERT INTO question_options(question_id,option_text,display_order) VALUES (:id,'bad order',0)",  # noqa: E501
                {"id": question_id},
            ),
            (
                "INSERT INTO question_options(question_id,option_text,display_order) VALUES (:id,'duplicate order',1)",  # noqa: E501
                {"id": question_id},
            ),
            (
                "INSERT INTO question_options(question_id,option_text,display_order,is_correct) VALUES (:id,'another correct',2,true)",  # noqa: E501
                {"id": question_id},
            ),
        ):
            assert_rejected(integration_session, sql, params)

        # Deferred validation reads the final state and fires at transaction commit.
        for option_count, correct_count in ((0, 0), (1, 1), (2, 0)):
            invalid_id = uuid4()
            with pytest.raises(DBAPIError):
                with migrated_integration_engine.begin() as connection:
                    connection.execute(
                        text(
                            "INSERT INTO questions(id,topic_id,academic_class_id,question_text,difficulty,status) VALUES (:id,:topic,:class,'invalid review','easy','draft')"  # noqa: E501
                        ),
                        {"id": invalid_id, "topic": topic_id, "class": class_id},
                    )
                    for order in range(1, option_count + 1):
                        connection.execute(
                            text(
                                "INSERT INTO question_options(question_id,option_text,display_order,is_correct) VALUES (:id,:body,:order,:correct)"  # noqa: E501
                            ),
                            {
                                "id": invalid_id,
                                "body": f"Choice {order}",
                                "order": order,
                                "correct": order <= correct_count,
                            },
                        )
                    connection.execute(
                        text("UPDATE questions SET status='in_review' WHERE id=:id"),
                        {"id": invalid_id},
                    )
        valid_id = uuid4()
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO questions(id,topic_id,academic_class_id,question_text,difficulty,status) VALUES (:id,:topic,:class,'valid review','easy','draft')"  # noqa: E501
                ),
                {"id": valid_id, "topic": topic_id, "class": class_id},
            )
            connection.execute(
                text(
                    "INSERT INTO question_options(question_id,option_text,display_order,is_correct) VALUES (:id,'one',1,true),(:id,'two',2,false)"  # noqa: E501
                ),
                {"id": valid_id},
            )
            connection.execute(
                text("UPDATE questions SET status='in_review' WHERE id=:id"),
                {"id": valid_id},
            )
            connection.execute(
                text("DELETE FROM questions WHERE id=:id"), {"id": valid_id}
            )
        # Seeded class records are read only; synthetic rows are targeted below.
    finally:
        _cleanup_topic(migrated_integration_engine, subject_id, topic_id)


def test_published_and_archived_content_is_immutable_and_browser_roles_denied(
    integration_session: Session,
    migrated_integration_engine: Engine,
    integration_lock,
) -> None:
    _subject_id, topic_id = _new_topic(integration_session, uuid4())
    class_id = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3")
    ).scalar_one()
    question_id = _new_question(integration_session, topic_id, class_id)
    one = _new_option(integration_session, question_id, 1, True)
    two = _new_option(integration_session, question_id, 2)
    original = integration_session.execute(
        text(
            "SELECT created_at, updated_at, transaction_timestamp() AS tx "
            "FROM questions WHERE id=:id"
        ),
        {"id": question_id},
    ).one()
    integration_session.execute(
        text("UPDATE questions SET explanation='private draft note' WHERE id=:id"),
        {"id": question_id},
    )
    revised = integration_session.execute(
        text(
            "SELECT created_at, updated_at, transaction_timestamp() AS tx "
            "FROM questions WHERE id=:id"
        ),
        {"id": question_id},
    ).one()
    assert revised.created_at == original.created_at
    assert revised.updated_at == revised.tx
    assert_rejected(
        integration_session,
        "UPDATE questions SET id=:new WHERE id=:id",
        {"id": question_id, "new": uuid4()},
    )
    assert_rejected(
        integration_session,
        "UPDATE questions SET created_at=created_at - interval '1 day' WHERE id=:id",
        {"id": question_id},
    )
    assert_rejected(
        integration_session,
        "UPDATE question_options SET id=:new WHERE id=:id",
        {"id": one, "new": uuid4()},
    )
    assert_rejected(
        integration_session,
        "UPDATE question_options SET created_at=created_at - interval '1 day' "
        "WHERE id=:id",
        {"id": two},
    )
    assert_rejected(
        integration_session,
        "UPDATE questions SET status='published' WHERE id=:id",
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
    integration_session.flush()
    for statement, params in (
        (
            "UPDATE questions SET question_text='changed' WHERE id=:id",
            {"id": question_id},
        ),
        ("UPDATE questions SET status='draft' WHERE id=:id", {"id": question_id}),
        ("DELETE FROM questions WHERE id=:id", {"id": question_id}),
        (
            "INSERT INTO question_options(question_id,option_text,display_order) VALUES (:id,'late',3)",  # noqa: E501
            {"id": question_id},
        ),
        ("UPDATE question_options SET option_text='changed' WHERE id=:id", {"id": one}),
        ("DELETE FROM question_options WHERE id=:id", {"id": two}),
        (
            "UPDATE question_options SET question_id=:new WHERE id=:id",
            {"id": one, "new": uuid4()},
        ),
    ):
        assert_rejected(integration_session, statement, params)
    integration_session.execute(
        text("UPDATE questions SET status='archived' WHERE id=:id"), {"id": question_id}
    )
    assert_rejected(
        integration_session,
        "UPDATE questions SET explanation='late' WHERE id=:id",
        {"id": question_id},
    )
    assert_rejected(
        integration_session,
        "DELETE FROM question_options WHERE id=:id",
        {"id": one},
    )

    verify_integration_lock(integration_lock)
    for role in ("anon", "authenticated"):
        for table in ("questions", "question_options"):
            try:
                with migrated_integration_engine.begin() as connection:
                    connection.execute(text(f"SET LOCAL ROLE {role}"))
                    connection.execute(text(f"SELECT * FROM public.{table} LIMIT 1"))
                    raise AssertionError(f"{role} unexpectedly read {table}")
            except DBAPIError as error:
                require_permission_denied(error)


def test_option_lock_serializes_publication_with_concurrent_edit(
    migrated_integration_engine: Engine,
    integration_session: Session,
    integration_lock,
) -> None:
    subject_id, topic_id = _new_topic(integration_session, uuid4())
    class_id = integration_session.execute(
        text("SELECT id FROM academic_classes WHERE grade_level=3")
    ).scalar_one()
    question_id = _new_question(integration_session, topic_id, class_id)
    first = _new_option(integration_session, question_id, 1, True)
    second = _new_option(integration_session, question_id, 2)
    integration_session.commit()

    locked = Event()
    finish = Event()

    def change_options() -> None:
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text("UPDATE question_options SET is_correct=false WHERE id=:id"),
                {"id": first},
            )
            locked.set()
            finish.wait(timeout=3)
            connection.execute(
                text("UPDATE question_options SET is_correct=true WHERE id=:id"),
                {"id": second},
            )

    def publish() -> None:
        locked.wait(timeout=3)
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text("UPDATE questions SET status='in_review' WHERE id=:id"),
                {"id": question_id},
            )

    try:
        verify_integration_lock(integration_lock)
        with ThreadPoolExecutor(max_workers=2) as executor:
            edit_future = executor.submit(change_options)
            assert locked.wait(timeout=3)
            publish_future = executor.submit(publish)
            sleep(0.1)
            finish.set()
            edit_future.result(timeout=5)
            publish_future.result(timeout=5)
        with migrated_integration_engine.connect() as connection:
            state = connection.execute(
                text(
                    "SELECT q.status, count(o.id), count(*) FILTER (WHERE o.is_correct) FROM questions q JOIN question_options o ON o.question_id=q.id WHERE q.id=:id GROUP BY q.status"  # noqa: E501
                ),
                {"id": question_id},
            ).one()
        assert state == ("in_review", 2, 1)
    finally:
        _cleanup_topic(migrated_integration_engine, subject_id, topic_id)
