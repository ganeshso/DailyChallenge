"""Persistence queries for questions and their answer options."""

from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.modules.questions.models import Question, QuestionOption


def question_statement(
    *,
    topic_id: UUID | None = None,
    academic_class_id: UUID | None = None,
    difficulty: str | None = None,
    status_value: str | None = None,
) -> Select[tuple[Question]]:
    """Build a deterministic question listing with optional filters."""
    statement = select(Question)
    if topic_id is not None:
        statement = statement.where(Question.topic_id == topic_id)
    if academic_class_id is not None:
        statement = statement.where(Question.academic_class_id == academic_class_id)
    if difficulty is not None:
        statement = statement.where(Question.difficulty == difficulty)
    if status_value is not None:
        statement = statement.where(Question.status == status_value)
    return statement.order_by(Question.created_at.desc(), Question.id)


def list_questions(session: Session, **filters: object) -> list[Question]:
    """Return matching questions in stable creation/UUID order."""
    return list(session.scalars(question_statement(**filters)).all())


def get_question(
    session: Session, question_id: UUID, *, for_update: bool = False
) -> Question | None:
    """Fetch a question and refresh its attributes when acquiring a lock."""
    statement = select(Question).where(Question.id == question_id)
    if for_update:
        statement = statement.execution_options(
            populate_existing=True
        ).with_for_update()
    return session.scalar(statement)


def get_options(session: Session, question_id: UUID) -> list[QuestionOption]:
    """Return a question's options in display order."""
    return list(
        session.scalars(
            select(QuestionOption)
            .where(QuestionOption.question_id == question_id)
            .order_by(QuestionOption.display_order, QuestionOption.id)
        ).all()
    )


def options_for_questions(
    session: Session, question_ids: list[UUID]
) -> dict[UUID, list[QuestionOption]]:
    """Batch-load ordered option sets for question list responses."""
    grouped = {question_id: [] for question_id in question_ids}
    if not question_ids:
        return grouped
    options = session.scalars(
        select(QuestionOption)
        .where(QuestionOption.question_id.in_(question_ids))
        .order_by(
            QuestionOption.question_id, QuestionOption.display_order, QuestionOption.id
        )
    ).all()
    for option in options:
        grouped[option.question_id].append(option)
    return grouped


def lock_catalog_eligibility(
    session: Session, topic_id: UUID, academic_class_id: UUID
) -> None:
    """Lock and validate active subject, topic, and class in catalog lock order."""
    from fastapi import HTTPException
    from sqlalchemy import select

    from app.modules.subjects import repository as catalog_repository
    from app.modules.subjects.models import TopicAcademicClass

    topic_snapshot = catalog_repository.get_topic(session, topic_id)
    if topic_snapshot is None:
        raise HTTPException(422, "The selected topic does not exist.")
    subject_id = topic_snapshot.subject_id
    subjects = catalog_repository.lock_subjects(session, {subject_id})
    topic = catalog_repository.get_topic(session, topic_id, for_update=True)
    if topic is None or topic.subject_id != subject_id:
        raise HTTPException(409, "Topic classification changed. Please retry.")
    classes = catalog_repository.lock_classes(session, {academic_class_id})
    subject = subjects.get(subject_id)
    academic_class = classes.get(academic_class_id)
    if subject is None or academic_class is None:
        raise HTTPException(
            422, "The selected subject, topic, or class is unavailable."
        )
    if subject.status != "active" or topic.status != "active":
        raise HTTPException(422, "Questions require an active subject and topic.")
    if academic_class.status != "active":
        raise HTTPException(422, "Questions require an active academic class.")
    applicable = session.scalar(
        select(TopicAcademicClass.topic_id).where(
            TopicAcademicClass.topic_id == topic_id,
            TopicAcademicClass.academic_class_id == academic_class_id,
        )
    )
    if applicable is None:
        raise HTTPException(422, "The selected topic does not apply to this class.")
