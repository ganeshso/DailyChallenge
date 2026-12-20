"""Authenticated teacher/admin question-bank endpoints."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.modules.questions import services
from app.modules.questions.schemas import (
    QuestionCreate,
    QuestionStatusUpdate,
    QuestionUpdate,
    StaffQuestionResponse,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import (
    ActiveUserProfile,
    get_user_session,
    require_roles,
)

router = APIRouter()
_staff = require_roles(ApplicationRole.ADMIN, ApplicationRole.TEACHER)


@router.get(
    "/questions", response_model=list[StaffQuestionResponse], tags=["questions"]
)
def list_questions(
    topic_id: UUID | None = None,
    academic_class_id: UUID | None = None,
    difficulty: Literal["easy", "medium", "hard"] | None = None,
    status: Literal["draft", "in_review", "published", "archived"] | None = None,
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> list[StaffQuestionResponse]:
    return services.list_questions(
        session,
        topic_id=topic_id,
        academic_class_id=academic_class_id,
        difficulty=difficulty,
        status_value=status,
    )


@router.post(
    "/questions",
    response_model=StaffQuestionResponse,
    status_code=201,
    tags=["questions"],
)
def create_question(
    data: QuestionCreate,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> StaffQuestionResponse:
    return services.create_question(session, current, data)


@router.get(
    "/questions/{question_id}",
    response_model=StaffQuestionResponse,
    tags=["questions"],
)
def get_question(
    question_id: UUID,
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> StaffQuestionResponse:
    return services.get_question(session, question_id)


@router.patch(
    "/questions/{question_id}",
    response_model=StaffQuestionResponse,
    tags=["questions"],
)
def update_question(
    question_id: UUID,
    data: QuestionUpdate,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> StaffQuestionResponse:
    return services.update_question(session, current, question_id, data)


@router.patch(
    "/questions/{question_id}/status",
    response_model=StaffQuestionResponse,
    tags=["questions"],
)
def update_question_status(
    question_id: UUID,
    data: QuestionStatusUpdate,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> StaffQuestionResponse:
    return services.update_question_status(session, current, question_id, data)
