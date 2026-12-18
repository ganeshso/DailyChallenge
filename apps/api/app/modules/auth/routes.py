"""Authentication endpoints."""

from fastapi import APIRouter, Depends

from app.modules.auth.dependencies import AuthenticatedUser, get_current_user
from app.modules.auth.schemas import AuthenticatedUserResponse

router = APIRouter(prefix="/auth")


@router.get("/me", response_model=AuthenticatedUserResponse)
def get_authenticated_user(
    user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUserResponse:
    """Return only the identity established by the verified access token."""
    return AuthenticatedUserResponse(user_id=user.user_id)
