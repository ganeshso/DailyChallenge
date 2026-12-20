"""Authorized question-bank use cases with transactional lifecycle checks."""

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.questions import repository
from app.modules.questions.models import Question, QuestionOption
from app.modules.questions.schemas import (
    QuestionCreate,
    QuestionStatusUpdate,
    QuestionUpdate,
    StaffQuestionOptionResponse,
    StaffQuestionResponse,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import ActiveUserProfile


def list_questions(
    session: Session,
    *,
    topic_id: UUID | None = None,
    academic_class_id: UUID | None = None,
    difficulty: str | None = None,
    status_value: str | None = None,
) -> list[StaffQuestionResponse]:
    try:
        questions = repository.list_questions(
            session,
            topic_id=topic_id,
            academic_class_id=academic_class_id,
            difficulty=difficulty,
            status_value=status_value,
        )
        options = repository.options_for_questions(
            session, [question.id for question in questions]
        )
        return [_response(question, options[question.id]) for question in questions]
    except SQLAlchemyError:
        raise _unavailable() from None


def get_question(session: Session, question_id: UUID) -> StaffQuestionResponse:
    try:
        question = repository.get_question(session, question_id)
        if question is None:
            raise HTTPException(404, "Question not found.")
        return _response(question, repository.get_options(session, question_id))
    except HTTPException:
        raise
    except SQLAlchemyError:
        raise _unavailable() from None


def create_question(
    session: Session, current: ActiveUserProfile, data: QuestionCreate
) -> StaffQuestionResponse:
    try:
        repository.lock_catalog_eligibility(
            session, data.topic_id, data.academic_class_id
        )
        question = Question(
            topic_id=data.topic_id,
            academic_class_id=data.academic_class_id,
            question_text=data.question_text,
            difficulty=data.difficulty,
            explanation=data.explanation,
            status="draft",
            created_by_user_profile_id=current.profile.id,
        )
        session.add(question)
        session.flush()
        _insert_options(session, question.id, data.options)
        session.commit()
        session.refresh(question)
        return _response(question, repository.get_options(session, question.id))
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError as error:
        session.rollback()
        raise _integrity_error(error) from None
    except DBAPIError as error:
        session.rollback()
        raise _database_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None
    except Exception:
        session.rollback()
        raise


def update_question(
    session: Session,
    current: ActiveUserProfile,
    question_id: UUID,
    data: QuestionUpdate,
) -> StaffQuestionResponse:
    try:
        snapshot = repository.get_question(session, question_id)
        if snapshot is None:
            raise HTTPException(404, "Question not found.")
        snapshot_topic_id = UUID(str(snapshot.topic_id))
        snapshot_academic_class_id = UUID(str(snapshot.academic_class_id))
        changes = data.model_dump(exclude_unset=True)
        resulting_topic = changes.get("topic_id", snapshot_topic_id)
        resulting_class = changes.get("academic_class_id", snapshot_academic_class_id)
        classification_changed = (
            resulting_topic != snapshot_topic_id
            or resulting_class != snapshot_academic_class_id
        )
        if classification_changed:
            repository.lock_catalog_eligibility(
                session, resulting_topic, resulting_class
            )

        question = repository.get_question(session, question_id, for_update=True)
        if question is None:
            raise HTTPException(404, "Question not found.")
        _require_editable(current, question)
        if (question.topic_id, question.academic_class_id) != (
            snapshot_topic_id,
            snapshot_academic_class_id,
        ):
            raise HTTPException(
                409, "Question changed during the update. Please retry."
            )
        options = changes.pop("options", None)
        if options is not None and question.status == "in_review":
            _require_complete_options(options)
        for field, value in changes.items():
            setattr(question, field, value)
        if options is not None:
            existing = repository.get_options(session, question_id)
            for option in existing:
                session.delete(option)
            session.flush()
            _insert_options(session, question_id, options)
        session.commit()
        session.refresh(question)
        return _response(question, repository.get_options(session, question_id))
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError as error:
        session.rollback()
        raise _integrity_error(error) from None
    except DBAPIError as error:
        session.rollback()
        raise _database_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None
    except Exception:
        session.rollback()
        raise


def update_question_status(
    session: Session,
    current: ActiveUserProfile,
    question_id: UUID,
    data: QuestionStatusUpdate,
) -> StaffQuestionResponse:
    try:
        snapshot = repository.get_question(session, question_id)
        if snapshot is None:
            raise HTTPException(404, "Question not found.")
        snapshot_topic_id = UUID(str(snapshot.topic_id))
        snapshot_academic_class_id = UUID(str(snapshot.academic_class_id))
        target_status = data.status
        if target_status in {"in_review", "published"}:
            repository.lock_catalog_eligibility(
                session, snapshot_topic_id, snapshot_academic_class_id
            )
        question = repository.get_question(session, question_id, for_update=True)
        if question is None:
            raise HTTPException(404, "Question not found.")
        if (question.topic_id, question.academic_class_id) != (
            snapshot_topic_id,
            snapshot_academic_class_id,
        ):
            raise HTTPException(409, "Question classification changed. Please retry.")
        _require_status_permission(current, question, target_status)
        _validate_transition(question.status, target_status)
        if target_status in {"in_review", "published"}:
            _require_complete_options(repository.get_options(session, question_id))
        question.status = target_status
        session.commit()
        session.refresh(question)
        return _response(question, repository.get_options(session, question_id))
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError as error:
        session.rollback()
        raise _integrity_error(error) from None
    except DBAPIError as error:
        session.rollback()
        raise _database_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None
    except Exception:
        session.rollback()
        raise


def _require_editable(current: ActiveUserProfile, question: Question) -> None:
    if question.status not in {"draft", "in_review"}:
        raise HTTPException(409, "Only draft or in-review questions can be edited.")
    if ApplicationRole.ADMIN not in current.roles and (
        question.created_by_user_profile_id != current.profile.id
    ):
        raise HTTPException(403, "Teachers can edit only their own questions.")


def _require_status_permission(
    current: ActiveUserProfile, question: Question, target: str
) -> None:
    if target == "archived" and ApplicationRole.ADMIN not in current.roles:
        if question.created_by_user_profile_id != current.profile.id:
            raise HTTPException(403, "Teachers can archive only their own questions.")
    elif target == "in_review" and ApplicationRole.ADMIN not in current.roles:
        if question.created_by_user_profile_id != current.profile.id:
            raise HTTPException(403, "Teachers can submit only their own drafts.")


def _validate_transition(previous: str, target: str) -> None:
    valid = {
        "draft": {"in_review"},
        "in_review": {"draft", "published"},
        "published": {"archived"},
        "archived": set(),
    }
    if target not in valid.get(previous, set()):
        raise HTTPException(409, "Invalid question lifecycle transition.")


def _require_complete_options(options: list) -> None:
    if (
        len(options) < 2
        or sum(
            option.get("is_correct", False)
            if isinstance(option, dict)
            else option.is_correct
            for option in options
        )
        != 1
    ):
        raise HTTPException(
            422,
            "Review and publication require at least two options and "
            "one correct option.",
        )


def _insert_options(session: Session, question_id: UUID, inputs: list) -> None:
    for item in inputs:
        values = item if isinstance(item, dict) else item.model_dump()
        session.add(
            QuestionOption(
                question_id=question_id,
                option_text=values["option_text"],
                display_order=values["display_order"],
                is_correct=values.get("is_correct", False),
            )
        )
    session.flush()


def _response(
    question: Question, options: list[QuestionOption]
) -> StaffQuestionResponse:
    return StaffQuestionResponse(
        id=question.id,
        topic_id=question.topic_id,
        academic_class_id=question.academic_class_id,
        question_text=question.question_text,
        difficulty=question.difficulty,
        explanation=question.explanation,
        status=question.status,
        created_by_user_profile_id=question.created_by_user_profile_id,
        created_at=question.created_at,
        updated_at=question.updated_at,
        options=[
            StaffQuestionOptionResponse(
                id=option.id,
                option_text=option.option_text,
                display_order=option.display_order,
                is_correct=option.is_correct,
            )
            for option in options
        ],
    )


def _constraint_name(error: IntegrityError) -> str | None:
    return getattr(getattr(error.orig, "diag", None), "constraint_name", None)


def _integrity_error(error: IntegrityError) -> HTTPException:
    constraint = _constraint_name(error)
    if constraint in {
        "fk_questions_topic",
        "fk_questions_academic_class",
        "fk_questions_author_profile",
        "fk_question_options_question",
    }:
        return HTTPException(422, "A selected question association is invalid.")
    if constraint in {"uq_question_options_order", "uq_question_options_one_correct"}:
        return HTTPException(422, "Question options contain conflicting values.")
    return HTTPException(409, "Question data conflicts with existing records.")


def _database_error(error: DBAPIError) -> HTTPException:
    sqlstate = getattr(error.orig, "sqlstate", None)
    if sqlstate in {"P0001", "23505", "23514", "23503"}:
        return HTTPException(
            409, "Question lifecycle or data conflicts with stored records."
        )
    return _unavailable()


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Database is unavailable.",
    )
