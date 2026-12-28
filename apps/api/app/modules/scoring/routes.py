"""Authenticated manual scoring operations."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.modules.scoring import read_models, services
from app.modules.scoring.read_schemas import (
    GroupLeaderboardResponse,
    StudentProgressResponse,
)
from app.modules.scoring.schemas import SettlementResponse
from app.modules.users.models import ApplicationRole
from app.modules.users.services import (
    ActiveUserProfile,
    get_user_session,
    require_roles,
)

router = APIRouter(tags=["scoring"])
_staff = require_roles(ApplicationRole.ADMIN, ApplicationRole.TEACHER)


@router.post(
    "/challenges/{challenge_id}/settle",
    response_model=SettlementResponse,
    status_code=status.HTTP_201_CREATED,
)
def settle_challenge(
    challenge_id: UUID,
    response: Response,
    current: Annotated[ActiveUserProfile, Depends(_staff)],
    session: Annotated[Session, Depends(get_user_session)],
) -> SettlementResponse:
    """Settle a closed challenge once, after all relevant inbound work is safe."""
    result = services.settle_challenge(session, current, challenge_id)
    if not result.created:
        response.status_code = status.HTTP_200_OK
    settlement = result.settlement
    return SettlementResponse(
        settlement_id=settlement.id,
        challenge_id=settlement.challenge_id,
        policy_version=settlement.policy_version,
        participant_count=settlement.participant_count,
        answered_count=settlement.answered_count,
        correct_count=settlement.correct_count,
        settled_at=settlement.settled_at,
    )


@router.get(
    "/groups/{group_id}/leaderboard",
    response_model=GroupLeaderboardResponse,
)
def get_group_leaderboard(
    group_id: UUID,
    current: Annotated[ActiveUserProfile, Depends(_staff)],
    session: Annotated[Session, Depends(get_user_session)],
) -> GroupLeaderboardResponse:
    """Read all-time settled rankings for an authorized learning group."""
    return read_models.get_group_leaderboard(session, current, group_id)


@router.get(
    "/groups/{group_id}/students/{student_id}/progress",
    response_model=StudentProgressResponse,
)
def get_student_progress(
    group_id: UUID,
    student_id: UUID,
    current: Annotated[ActiveUserProfile, Depends(_staff)],
    session: Annotated[Session, Depends(get_user_session)],
) -> StudentProgressResponse:
    """Read authorized all-time progress from settled ledger evidence."""
    return read_models.get_student_progress(session, current, group_id, student_id)
