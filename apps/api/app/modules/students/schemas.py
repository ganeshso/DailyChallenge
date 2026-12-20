"""Allowlisted request and response schemas for student records."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


def _normalize_display_name(value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError("Display name is required.")
    if len(normalized) > 120:
        raise ValueError("Display name must be at most 120 characters.")
    return normalized


class StudentCreate(BaseModel):
    """Create a student with a required active class assignment."""

    model_config = ConfigDict(extra="forbid")

    display_name: str
    academic_class_id: UUID
    user_profile_id: UUID | None = None

    @field_validator("display_name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return _normalize_display_name(value)


class StudentUpdate(BaseModel):
    """Update allowlisted student fields."""

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = None
    academic_class_id: UUID | None = None
    user_profile_id: UUID | None = None
    status: Literal["active", "inactive"] | None = None

    @field_validator("display_name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        return _normalize_display_name(value) if value is not None else None

    @model_validator(mode="after")
    def require_change(self) -> "StudentUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one student field must be provided.")
        for field_name in ("display_name", "academic_class_id", "status"):
            if (
                field_name in self.model_fields_set
                and getattr(self, field_name) is None
            ):
                raise ValueError(f"{field_name} cannot be null.")
        return self


class StudentResponse(BaseModel):
    """Explicit roster fields without Auth credentials or profile attributes."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    display_name: str
    academic_class_id: UUID
    user_profile_id: UUID | None
    status: Literal["active", "inactive"]
    created_at: datetime
    updated_at: datetime
