"""Authenticated academic class endpoints."""

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.modules.classes import services
from app.modules.classes.schemas import (
    AcademicClassCreate,
    AcademicClassResponse,
    AcademicClassUpdate,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import (
    ActiveUserProfile,
    get_user_session,
    require_roles,
)

router = APIRouter(prefix="/classes")
_staff = require_roles(ApplicationRole.ADMIN, ApplicationRole.TEACHER)
_admin = require_roles(ApplicationRole.ADMIN)


@router.get("", response_model=list[AcademicClassResponse])
def list_classes(
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> list[AcademicClassResponse]:
    return services.list_classes(session)


@router.get("/{class_id}", response_model=AcademicClassResponse)
def get_class(
    class_id: UUID,
    _: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> AcademicClassResponse:
    return services.get_class(session, class_id)


@router.post("", response_model=AcademicClassResponse, status_code=201)
def create_class(
    data: AcademicClassCreate,
    _: ActiveUserProfile = Depends(_admin),
    session: Session = Depends(get_user_session),
) -> AcademicClassResponse:
    return services.create_class(session, data)


@router.patch("/{class_id}", response_model=AcademicClassResponse)
def update_class(
    class_id: UUID,
    data: AcademicClassUpdate,
    _: ActiveUserProfile = Depends(_admin),
    session: Session = Depends(get_user_session),
) -> AcademicClassResponse:
    return services.update_class(session, class_id, data)
