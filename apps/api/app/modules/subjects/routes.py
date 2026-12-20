"""Authenticated subject and topic catalog endpoints."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.modules.subjects import services
from app.modules.subjects.schemas import (
    SubjectCreate,
    SubjectResponse,
    SubjectUpdate,
    TopicCreate,
    TopicResponse,
    TopicUpdate,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import (
    ActiveUserProfile,
    get_user_session,
    require_roles,
)

router = APIRouter()
_staff = require_roles(ApplicationRole.ADMIN, ApplicationRole.TEACHER)
_admin = require_roles(ApplicationRole.ADMIN)


@router.get("/subjects", response_model=list[SubjectResponse], tags=["subjects"])
def list_subjects(
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> list[SubjectResponse]:
    return services.list_subjects(session)


@router.post(
    "/subjects", response_model=SubjectResponse, status_code=201, tags=["subjects"]
)
def create_subject(
    data: SubjectCreate,
    _: ActiveUserProfile = Depends(_admin),
    session: Session = Depends(get_user_session),
) -> SubjectResponse:
    return services.create_subject(session, data)


@router.get("/subjects/{subject_id}", response_model=SubjectResponse, tags=["subjects"])
def get_subject(
    subject_id: UUID,
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> SubjectResponse:
    return services.get_subject(session, subject_id)


@router.patch(
    "/subjects/{subject_id}", response_model=SubjectResponse, tags=["subjects"]
)
def update_subject(
    subject_id: UUID,
    data: SubjectUpdate,
    _: ActiveUserProfile = Depends(_admin),
    session: Session = Depends(get_user_session),
) -> SubjectResponse:
    return services.update_subject(session, subject_id, data)


@router.get("/topics", response_model=list[TopicResponse], tags=["topics"])
def list_topics(
    subject_id: UUID | None = None,
    academic_class_id: UUID | None = None,
    status: Literal["active", "inactive"] | None = None,
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> list[TopicResponse]:
    return services.list_topics(
        session,
        subject_id=subject_id,
        academic_class_id=academic_class_id,
        status_value=status,
    )


@router.post("/topics", response_model=TopicResponse, status_code=201, tags=["topics"])
def create_topic(
    data: TopicCreate,
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> TopicResponse:
    return services.create_topic(session, data)


@router.get("/topics/{topic_id}", response_model=TopicResponse, tags=["topics"])
def get_topic(
    topic_id: UUID,
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> TopicResponse:
    return services.get_topic(session, topic_id)


@router.patch("/topics/{topic_id}", response_model=TopicResponse, tags=["topics"])
def update_topic(
    topic_id: UUID,
    data: TopicUpdate,
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> TopicResponse:
    return services.update_topic(session, topic_id, data)
