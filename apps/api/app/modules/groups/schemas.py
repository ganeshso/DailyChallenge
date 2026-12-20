"""Allowlisted request and response schemas for groups and memberships."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


def _normalize_group_name(value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError("Group name is required.")
    if len(normalized) > 120:
        raise ValueError("Group name must be at most 120 characters.")
    return normalized


class LearningGroupCreate(BaseModel):
    """Allowlisted group creation fields; ownership is assigned by the API."""

    model_config = ConfigDict(extra="forbid")

    name: str
    academic_class_id: UUID | None = None
    status: Literal["active", "inactive"] = "active"

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return _normalize_group_name(value)


class LearningGroupUpdate(BaseModel):
    """Allowlisted group updates without owner or audit fields."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    academic_class_id: UUID | None = None
    status: Literal["active", "inactive"] | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        return _normalize_group_name(value) if value is not None else None

    @model_validator(mode="after")
    def require_change(self) -> "LearningGroupUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one group field must be provided.")
        for field_name in ("name", "status"):
            if (
                field_name in self.model_fields_set
                and getattr(self, field_name) is None
            ):
                raise ValueError(f"{field_name} cannot be null.")
        return self


class GroupMemberCreate(BaseModel):
    """The student is the only client-selectable membership field."""

    model_config = ConfigDict(extra="forbid")

    student_id: UUID


class LearningGroupResponse(BaseModel):
    """Public group details without unrelated profile information."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    academic_class_id: UUID | None
    status: Literal["active", "inactive"]
    created_at: datetime
    updated_at: datetime


class GroupMemberResponse(BaseModel):
    """Active membership and minimal student roster fields."""

    membership_id: UUID
    student_id: UUID
    display_name: str
    academic_class_id: UUID
    student_status: Literal["active", "inactive"]
    joined_at: datetime


class GroupMembershipResponse(GroupMemberResponse):
    """Membership response including its persisted lifecycle state."""

    group_id: UUID
    status: Literal["active", "inactive"]
    deactivated_at: datetime | None
    created_at: datetime
    updated_at: datetime


def member_response(membership, student) -> GroupMemberResponse:
    """Build an explicit active roster response from two persisted rows."""
    return GroupMemberResponse(
        membership_id=membership.id,
        student_id=student.id,
        display_name=student.display_name,
        academic_class_id=student.academic_class_id,
        student_status=student.status,
        joined_at=membership.joined_at,
    )


def membership_response(membership, student) -> GroupMembershipResponse:
    """Build an explicit membership lifecycle response."""
    return GroupMembershipResponse(
        **member_response(membership, student).model_dump(),
        group_id=membership.learning_group_id,
        status=membership.status,
        deactivated_at=membership.deactivated_at,
        created_at=membership.created_at,
        updated_at=membership.updated_at,
    )
