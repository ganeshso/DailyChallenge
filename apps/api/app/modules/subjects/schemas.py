"""Allowlisted request and response schemas for subject and topic catalogs."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def normalize_name(value: str) -> str:
    """Trim and require a nonblank catalog name of at most 100 characters."""
    normalized = value.strip()
    if not normalized:
        raise ValueError("Name must not be blank.")
    if len(normalized) > 100:
        raise ValueError("Name must be at most 100 characters.")
    return normalized


class SubjectCreate(BaseModel):
    """Create a subject catalog record."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str | None = None
    status: Literal["active", "inactive"] = "active"

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return normalize_name(value)


class SubjectUpdate(BaseModel):
    """Update a subject's name, description, or lifecycle status."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    status: Literal["active", "inactive"] | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return None if value is None else normalize_name(value)

    @model_validator(mode="after")
    def require_change(self) -> "SubjectUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one subject field must be provided.")
        if any(
            getattr(self, field) is None
            for field in ("name", "status")
            if field in self.model_fields_set
        ):
            raise ValueError("Subject name and status cannot be null.")
        return self


class TopicCreate(BaseModel):
    """Create a topic and its applicable class associations."""

    model_config = ConfigDict(extra="forbid")

    subject_id: UUID
    name: str
    description: str | None = None
    display_order: int = Field(default=0, ge=0)
    status: Literal["active", "inactive"] = "active"
    academic_class_ids: list[UUID] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return normalize_name(value)

    @field_validator("academic_class_ids")
    @classmethod
    def reject_duplicate_classes(cls, values: list[UUID]) -> list[UUID]:
        if len(values) != len(set(values)):
            raise ValueError("Academic class IDs must be unique.")
        return values


class TopicUpdate(BaseModel):
    """Update topic fields and optionally replace class applicability."""

    model_config = ConfigDict(extra="forbid")

    subject_id: UUID | None = None
    name: str | None = None
    description: str | None = None
    display_order: int | None = Field(default=None, ge=0)
    status: Literal["active", "inactive"] | None = None
    academic_class_ids: list[UUID] | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return None if value is None else normalize_name(value)

    @field_validator("academic_class_ids")
    @classmethod
    def reject_duplicate_classes(cls, values: list[UUID] | None) -> list[UUID] | None:
        if values is not None and len(values) != len(set(values)):
            raise ValueError("Academic class IDs must be unique.")
        return values

    @model_validator(mode="after")
    def require_change(self) -> "TopicUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one topic field must be provided.")
        if any(
            getattr(self, field) is None
            for field in (
                "subject_id",
                "name",
                "display_order",
                "status",
                "academic_class_ids",
            )
            if field in self.model_fields_set
        ):
            raise ValueError("Topic fields cannot be null.")
        return self


class SubjectResponse(BaseModel):
    """Explicit public fields for a subject."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    status: Literal["active", "inactive"]
    created_at: datetime
    updated_at: datetime


class TopicResponse(BaseModel):
    """Explicit public fields for a topic and its class applicability."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    subject_id: UUID
    name: str
    description: str | None
    display_order: int
    status: Literal["active", "inactive"]
    academic_class_ids: list[UUID]
    created_at: datetime
    updated_at: datetime
