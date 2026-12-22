"""Authenticated teacher/admin challenge management endpoints."""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.modules.challenges import services
from app.modules.challenges.schemas import (
    ChallengeCreate,
    ChallengeResponse,
    ChallengeStatus,
    ChallengeUpdate,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import (
    ActiveUserProfile,
    get_user_session,
    require_roles,
)

router = APIRouter(prefix="/challenges", tags=["challenges"])
_staff = require_roles(ApplicationRole.ADMIN, ApplicationRole.TEACHER)


@router.get("", response_model=list[ChallengeResponse])
def list_challenges(
    learning_group_id: UUID | None = None,
    status_value: Annotated[ChallengeStatus | None, Query(alias="status")] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> list[ChallengeResponse]:
    return services.list_challenges(
        session,
        current,
        learning_group_id=learning_group_id,
        status_value=status_value,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=ChallengeResponse, status_code=status.HTTP_201_CREATED)
def create_challenge(
    data: ChallengeCreate,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> ChallengeResponse:
    return services.create_challenge(session, current, data)


@router.get("/{challenge_id}", response_model=ChallengeResponse)
def get_challenge(
    challenge_id: UUID,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> ChallengeResponse:
    return services.get_challenge(session, current, challenge_id)


@router.patch("/{challenge_id}", response_model=ChallengeResponse)
def update_challenge(
    challenge_id: UUID,
    data: ChallengeUpdate,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> ChallengeResponse:
    return services.update_challenge(session, current, challenge_id, data)


@router.post("/{challenge_id}/publish", response_model=ChallengeResponse)
def publish_challenge(
    challenge_id: UUID,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> ChallengeResponse:
    return services.publish_challenge(session, current, challenge_id)


@router.post("/{challenge_id}/close", response_model=ChallengeResponse)
def close_challenge(
    challenge_id: UUID,
    current: ActiveUserProfile = Depends(_staff),
    session: Session = Depends(get_user_session),
) -> ChallengeResponse:
    return services.close_challenge(session, current, challenge_id)
