"""Authenticated, owner-scoped learning group endpoints."""

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.modules.groups import services
from app.modules.groups.schemas import (
    GroupMemberCreate,
    GroupMemberResponse,
    GroupMembershipResponse,
    LearningGroupCreate,
    LearningGroupResponse,
    LearningGroupUpdate,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import (
    ActiveUserProfile,
    get_user_session,
    require_roles,
)

router = APIRouter(prefix="/groups")
_staff = require_roles(ApplicationRole.ADMIN, ApplicationRole.TEACHER)


@router.get("", response_model=list[LearningGroupResponse])
def list_groups(
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> list[LearningGroupResponse]:
    return services.list_groups(session, current)


@router.post(
    "", response_model=LearningGroupResponse, status_code=status.HTTP_201_CREATED
)
def create_group(
    data: LearningGroupCreate,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> LearningGroupResponse:
    return services.create_group(session, current, data)


@router.get("/{group_id}", response_model=LearningGroupResponse)
def get_group(
    group_id: UUID,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> LearningGroupResponse:
    return services.get_group(session, current, group_id)


@router.patch("/{group_id}", response_model=LearningGroupResponse)
def update_group(
    group_id: UUID,
    data: LearningGroupUpdate,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> LearningGroupResponse:
    return services.update_group(session, current, group_id, data)


@router.get("/{group_id}/members", response_model=list[GroupMemberResponse])
def list_members(
    group_id: UUID,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> list[GroupMemberResponse]:
    return services.list_members(session, current, group_id)


@router.post(
    "/{group_id}/members",
    response_model=GroupMembershipResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_member(
    group_id: UUID,
    data: GroupMemberCreate,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> GroupMembershipResponse:
    return services.add_member(session, current, group_id, data.student_id)


@router.delete(
    "/{group_id}/members/{student_id}", response_model=GroupMembershipResponse
)
def remove_member(
    group_id: UUID,
    student_id: UUID,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> GroupMembershipResponse:
    return services.remove_member(session, current, group_id, student_id)
