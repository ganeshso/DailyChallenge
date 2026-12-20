"""Database queries for subject, topic, and class applicability catalogs."""

from uuid import UUID

from sqlalchemy import Select, delete, func, select
from sqlalchemy.orm import Session

from app.modules.classes.models import AcademicClass
from app.modules.subjects.models import Subject, Topic, TopicAcademicClass


def list_subjects(session: Session) -> list[Subject]:
    """Return subjects in stable case-insensitive name order."""
    return list(
        session.scalars(
            select(Subject).order_by(func.lower(Subject.name), Subject.id)
        ).all()
    )


def get_subject(
    session: Session, subject_id: UUID, *, for_update: bool = False
) -> Subject | None:
    """Find a subject and refresh its state when acquiring a row lock."""
    statement = select(Subject).where(Subject.id == subject_id)
    if for_update:
        statement = statement.execution_options(
            populate_existing=True
        ).with_for_update()
    return session.scalar(statement)


def lock_subjects(session: Session, subject_ids: set[UUID]) -> dict[UUID, Subject]:
    """Lock subjects by UUID order to keep multi-subject operations consistent."""
    if not subject_ids:
        return {}
    statement = (
        select(Subject)
        .where(Subject.id.in_(subject_ids))
        .order_by(Subject.id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    return {item.id: item for item in session.scalars(statement).all()}


def count_active_topics(session: Session, subject_id: UUID) -> int:
    """Count active topics in the locked subject's catalog."""
    return (
        session.scalar(
            select(func.count())
            .select_from(Topic)
            .where(Topic.subject_id == subject_id, Topic.status == "active")
        )
        or 0
    )


def topic_statement(
    *,
    subject_id: UUID | None = None,
    academic_class_id: UUID | None = None,
    status_value: str | None = None,
) -> Select[tuple[Topic]]:
    """Build a deterministic, filterable topic query."""
    statement = select(Topic)
    if subject_id is not None:
        statement = statement.where(Topic.subject_id == subject_id)
    if academic_class_id is not None:
        statement = (
            statement.join(TopicAcademicClass, TopicAcademicClass.topic_id == Topic.id)
            .join(
                AcademicClass, AcademicClass.id == TopicAcademicClass.academic_class_id
            )
            .where(
                TopicAcademicClass.academic_class_id == academic_class_id,
                AcademicClass.status == "active",
            )
        )
    if status_value is not None:
        statement = statement.where(Topic.status == status_value)
    return statement.order_by(
        Topic.subject_id, Topic.display_order, Topic.name, Topic.id
    )


def list_topics(
    session: Session,
    *,
    subject_id: UUID | None = None,
    academic_class_id: UUID | None = None,
    status_value: str | None = None,
) -> list[Topic]:
    """Return topics in deterministic subject/order/name order."""
    return list(
        session.scalars(
            topic_statement(
                subject_id=subject_id,
                academic_class_id=academic_class_id,
                status_value=status_value,
            )
        )
        .unique()
        .all()
    )


def get_topic(
    session: Session, topic_id: UUID, *, for_update: bool = False
) -> Topic | None:
    """Find a topic and refresh its state when acquiring a row lock."""
    statement = select(Topic).where(Topic.id == topic_id)
    if for_update:
        statement = statement.execution_options(
            populate_existing=True
        ).with_for_update()
    return session.scalar(statement)


def lock_classes(session: Session, class_ids: set[UUID]) -> dict[UUID, AcademicClass]:
    """Lock class rows in UUID order and refresh loaded ORM state."""
    if not class_ids:
        return {}
    statement = (
        select(AcademicClass)
        .where(AcademicClass.id.in_(class_ids))
        .order_by(AcademicClass.id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    return {item.id: item for item in session.scalars(statement).all()}


def topic_class_ids(session: Session, topic_id: UUID) -> list[UUID]:
    """Return applicable class IDs in stable UUID order."""
    return list(
        session.scalars(
            select(TopicAcademicClass.academic_class_id)
            .where(TopicAcademicClass.topic_id == topic_id)
            .order_by(TopicAcademicClass.academic_class_id)
        ).all()
    )


def replace_topic_classes(
    session: Session, topic_id: UUID, class_ids: set[UUID]
) -> None:
    """Replace a topic's associations inside the caller's transaction."""
    existing = set(topic_class_ids(session, topic_id))
    for class_id in sorted(existing - class_ids):
        session.execute(
            delete(TopicAcademicClass).where(
                TopicAcademicClass.topic_id == topic_id,
                TopicAcademicClass.academic_class_id == class_id,
            )
        )
    for class_id in sorted(class_ids - existing):
        session.add(TopicAcademicClass(topic_id=topic_id, academic_class_id=class_id))
