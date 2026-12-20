"""Authenticated student roster endpoints."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.modules.students import services
from app.modules.students.schemas import StudentCreate, StudentResponse, StudentUpdate
from app.modules.users.models import ApplicationRole
from app.modules.users.services import (
    ActiveUserProfile,
    get_user_session,
    require_roles,
)

router = APIRouter(prefix="/students")
_staff = require_roles(ApplicationRole.ADMIN, ApplicationRole.TEACHER)


@router.get("", response_model=list[StudentResponse])
def list_students(
    class_id: UUID | None = Query(default=None, alias="academic_class_id"),
    status_filter: Literal["active", "inactive"] | None = Query(
        default=None, alias="status"
    ),
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> list[StudentResponse]:
    return services.list_students(
        session, class_id=class_id, status_filter=status_filter
    )


@router.get("/{student_id}", response_model=StudentResponse)
def get_student(
    student_id: UUID,
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> StudentResponse:
    return services.get_student(session, student_id)


@router.post("", response_model=StudentResponse, status_code=status.HTTP_201_CREATED)
def create_student(
    data: StudentCreate,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> StudentResponse:
    if data.user_profile_id is not None and ApplicationRole.ADMIN not in current.roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an administrator can link a login profile.",
        )
    return services.create_student(session, data)


@router.patch("/{student_id}", response_model=StudentResponse)
def update_student(
    student_id: UUID,
    data: StudentUpdate,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> StudentResponse:
    if (
        "user_profile_id" in data.model_fields_set
        and ApplicationRole.ADMIN not in current.roles
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an administrator can change a login profile link.",
        )
    return services.update_student(session, student_id, data)
