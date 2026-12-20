"""Allowlisted request and response schemas for academic classes."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AcademicClassCreate(BaseModel):
    """Create one canonical grade-level record."""

    model_config = ConfigDict(extra="forbid")

    grade_level: int = Field(ge=1, le=12)
    description: str | None = None
    status: Literal["active", "inactive"] = "active"


class AcademicClassUpdate(BaseModel):
    """Update a grade level, description, or lifecycle status."""

    model_config = ConfigDict(extra="forbid")

    grade_level: int | None = Field(default=None, ge=1, le=12)
    description: str | None = None
    status: Literal["active", "inactive"] | None = None

    @model_validator(mode="after")
    def require_change(self) -> "AcademicClassUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one class field must be provided.")
        if "grade_level" in self.model_fields_set and self.grade_level is None:
            raise ValueError("Grade level cannot be null.")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("Status cannot be null.")
        return self


class AcademicClassResponse(BaseModel):
    """Explicit public fields for an academic class."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    grade_level: int
    description: str | None
    status: Literal["active", "inactive"]
    created_at: datetime
    updated_at: datetime
