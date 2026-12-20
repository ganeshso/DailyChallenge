"""Subject/topic use cases with lifecycle-safe transactions."""

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.subjects import repository
from app.modules.subjects.models import Subject, Topic
from app.modules.subjects.schemas import (
    SubjectCreate,
    SubjectUpdate,
    TopicCreate,
    TopicResponse,
    TopicUpdate,
)


def list_subjects(session: Session) -> list[Subject]:
    try:
        return repository.list_subjects(session)
    except SQLAlchemyError:
        raise _unavailable() from None


def get_subject(session: Session, subject_id: UUID) -> Subject:
    try:
        subject = repository.get_subject(session, subject_id)
    except SQLAlchemyError:
        raise _unavailable() from None
    if subject is None:
        raise HTTPException(404, "Subject not found.")
    return subject


def create_subject(session: Session, data: SubjectCreate) -> Subject:
    subject = Subject(**data.model_dump())
    try:
        session.add(subject)
        session.commit()
        session.refresh(subject)
        return subject
    except IntegrityError as error:
        session.rollback()
        if _constraint_name(error) == "uq_subjects_name_lower":
            raise HTTPException(
                409, "A subject with that name already exists."
            ) from None
        raise HTTPException(
            409, "Subject data conflicts with existing records."
        ) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def update_subject(session: Session, subject_id: UUID, data: SubjectUpdate) -> Subject:
    try:
        subject = repository.get_subject(session, subject_id, for_update=True)
        if subject is None:
            raise HTTPException(404, "Subject not found.")
        changes = data.model_dump(exclude_unset=True)
        if changes.get("status") == "inactive" and repository.count_active_topics(
            session, subject_id
        ):
            raise HTTPException(
                409, "A subject with active topics cannot be deactivated."
            )
        for field, value in changes.items():
            setattr(subject, field, value)
        session.commit()
        session.refresh(subject)
        return subject
    except HTTPException:
        raise
    except IntegrityError as error:
        session.rollback()
        if _constraint_name(error) == "uq_subjects_name_lower":
            raise HTTPException(
                409, "A subject with that name already exists."
            ) from None
        raise HTTPException(
            409, "Subject data conflicts with existing records."
        ) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def list_topics(
    session: Session,
    *,
    subject_id: UUID | None = None,
    academic_class_id: UUID | None = None,
    status_value: str | None = None,
) -> list[TopicResponse]:
    try:
        topics = repository.list_topics(
            session,
            subject_id=subject_id,
            academic_class_id=academic_class_id,
            status_value=status_value,
        )
        class_ids = {
            topic.id: repository.topic_class_ids(session, topic.id) for topic in topics
        }
        return [_topic_response(topic, class_ids[topic.id]) for topic in topics]
    except SQLAlchemyError:
        raise _unavailable() from None


def get_topic(session: Session, topic_id: UUID) -> TopicResponse:
    try:
        topic = repository.get_topic(session, topic_id)
        if topic is None:
            raise HTTPException(404, "Topic not found.")
        return _topic_response(topic, repository.topic_class_ids(session, topic_id))
    except HTTPException:
        raise
    except SQLAlchemyError:
        raise _unavailable() from None


def create_topic(session: Session, data: TopicCreate) -> TopicResponse:
    requested_classes = set(data.academic_class_ids)
    try:
        subjects = repository.lock_subjects(session, {data.subject_id})
        subject = subjects.get(data.subject_id)
        if subject is None:
            raise _invalid("The selected subject does not exist.")
        if data.status == "active" and subject.status != "active":
            raise HTTPException(409, "An active topic requires an active subject.")
        _lock_new_classes(session, requested_classes)

        topic = Topic(
            subject_id=data.subject_id,
            name=data.name,
            description=data.description,
            display_order=data.display_order,
            status=data.status,
        )
        session.add(topic)
        session.flush()
        repository.replace_topic_classes(session, topic.id, requested_classes)
        session.commit()
        session.refresh(topic)
        return _topic_response(topic, repository.topic_class_ids(session, topic.id))
    except HTTPException:
        raise
    except IntegrityError as error:
        session.rollback()
        raise _topic_integrity_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def update_topic(session: Session, topic_id: UUID, data: TopicUpdate) -> TopicResponse:
    try:
        initial = repository.get_topic(session, topic_id)
        if initial is None:
            raise HTTPException(404, "Topic not found.")
        changes = data.model_dump(exclude_unset=True)
        old_subject_id = initial.subject_id
        new_subject_id = changes.get("subject_id", old_subject_id)
        subjects = repository.lock_subjects(session, {old_subject_id, new_subject_id})
        if new_subject_id not in subjects:
            raise _invalid("The selected subject does not exist.")

        topic = repository.get_topic(session, topic_id, for_update=True)
        if topic is None:
            raise HTTPException(404, "Topic not found.")
        if topic.subject_id not in subjects:
            raise HTTPException(
                409, "The topic changed during the update. Please retry."
            )
        resulting_subject = subjects[new_subject_id]
        resulting_status = changes.get("status", topic.status)
        if resulting_status == "active" and resulting_subject.status != "active":
            raise HTTPException(409, "An active topic requires an active subject.")

        requested_classes: set[UUID] | None = None
        if "academic_class_ids" in changes:
            requested_classes = set(changes.pop("academic_class_ids"))
            existing_classes = set(repository.topic_class_ids(session, topic_id))
            _lock_requested_classes(session, requested_classes, existing_classes)

        for field, value in changes.items():
            setattr(topic, field, value)
        if requested_classes is not None:
            repository.replace_topic_classes(session, topic_id, requested_classes)
        session.commit()
        session.refresh(topic)
        return _topic_response(topic, repository.topic_class_ids(session, topic_id))
    except HTTPException:
        raise
    except IntegrityError as error:
        session.rollback()
        raise _topic_integrity_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def _lock_new_classes(session: Session, class_ids: set[UUID]) -> None:
    classes = repository.lock_classes(session, class_ids)
    if classes.keys() != class_ids:
        raise _invalid("One or more academic classes do not exist.")
    if any(item.status != "active" for item in classes.values()):
        raise _invalid("New topic associations require active academic classes.")


def _lock_requested_classes(
    session: Session, class_ids: set[UUID], existing_ids: set[UUID]
) -> None:
    classes = repository.lock_classes(session, class_ids)
    if classes.keys() != class_ids:
        raise _invalid("One or more academic classes do not exist.")
    added_ids = class_ids - existing_ids
    if any(classes[class_id].status != "active" for class_id in added_ids):
        raise _invalid("New topic associations require active academic classes.")


def _topic_response(topic: Topic, class_ids: list[UUID]) -> TopicResponse:
    return TopicResponse.model_validate(
        {
            "id": topic.id,
            "subject_id": topic.subject_id,
            "name": topic.name,
            "description": topic.description,
            "display_order": topic.display_order,
            "status": topic.status,
            "academic_class_ids": class_ids,
            "created_at": topic.created_at,
            "updated_at": topic.updated_at,
        }
    )


def _constraint_name(error: IntegrityError) -> str | None:
    diagnostic = getattr(error.orig, "diag", None)
    return getattr(diagnostic, "constraint_name", None)


def _topic_integrity_error(error: IntegrityError) -> HTTPException:
    constraint = _constraint_name(error)
    if constraint == "uq_topics_subject_name_lower":
        return HTTPException(
            409, "A topic with that name already exists in this subject."
        )
    if constraint in {
        "fk_topics_subject",
        "fk_topic_academic_classes_academic_class",
    }:
        return _invalid("The selected subject or academic class does not exist.")
    if constraint == "fk_topic_academic_classes_topic":
        return _invalid("The selected topic does not exist.")
    return HTTPException(409, "Topic data conflicts with existing records.")


def _invalid(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail
    )


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Database is unavailable.",
    )
