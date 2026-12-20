"""Authenticated profile endpoints."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.modules.users.schemas import UserProfileResponse, UserProfileUpdate
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
    update_display_name,
)

router = APIRouter(prefix="/users")


def _response(current: ActiveUserProfile) -> UserProfileResponse:
    profile = current.profile
    return UserProfileResponse(
        user_id=profile.id,
        display_name=profile.display_name,
        account_status=profile.account_status,
        roles=sorted(current.roles, key=lambda role: role.value),
    )


@router.get("/me", response_model=UserProfileResponse)
def get_my_profile(
    current: ActiveUserProfile = Depends(get_active_profile),
) -> UserProfileResponse:
    """Return the caller's active profile and its stored application roles."""
    return _response(current)


@router.patch("/me", response_model=UserProfileResponse)
def update_my_profile(
    update: UserProfileUpdate,
    current: ActiveUserProfile = Depends(get_active_profile),
    session: Session = Depends(get_user_session),
) -> UserProfileResponse:
    """Update only the display name of the authenticated caller's profile."""
    return _response(update_display_name(session, current, update.display_name))
