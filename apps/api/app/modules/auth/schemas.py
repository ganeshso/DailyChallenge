"""HTTP schemas for authentication endpoints."""

from pydantic import BaseModel


class AuthenticatedUserResponse(BaseModel):
    """Minimal identity returned for the current authenticated user."""

    user_id: str
