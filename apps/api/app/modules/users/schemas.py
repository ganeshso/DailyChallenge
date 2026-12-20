"""Allowlisted user profile API schemas."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.users.models import ApplicationRole


class UserProfileResponse(BaseModel):
    """Public profile fields for the authenticated caller."""

    user_id: UUID
    display_name: str
    account_status: Literal["active", "suspended", "deactivated"]
    roles: list[ApplicationRole]


class UserProfileUpdate(BaseModel):
    """Only the caller's display name can be changed through this API."""

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=120)

    @field_validator("display_name")
    @classmethod
    def normalize_display_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Display name is required.")
        if len(normalized) > 120:
            raise ValueError("Display name must be at most 120 characters.")
        return normalized
