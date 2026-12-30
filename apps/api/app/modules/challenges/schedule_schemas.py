"""Allowlisted publication schedule request and response schemas."""

from datetime import datetime, time
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.challenges.schemas import DEFAULT_CHALLENGE_TIME_ZONE

ScheduleStatus = Literal[
    "scheduled", "needs_reapproval", "paused", "cancelled", "published", "expired"
]


class PublicationScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_publication_time: time = time(17, 0)
    time_zone: str = DEFAULT_CHALLENGE_TIME_ZONE
    missed_publication_grace_minutes: int = Field(
        default=15, ge=0, le=1440, strict=True
    )
    authorize_automation: bool = False

    @field_validator("local_publication_time")
    @classmethod
    def local_time_has_no_offset(cls, value: time) -> time:
        if value.tzinfo is not None:
            raise ValueError("local_publication_time must be a local wall time.")
        return value

    @field_validator("time_zone")
    @classmethod
    def nonblank_zone(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("An IANA time_zone is required.")
        return value


class PublicationScheduleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_publication_time: time | None = None
    time_zone: str | None = None
    missed_publication_grace_minutes: int | None = Field(
        default=None, ge=0, le=1440, strict=True
    )

    @field_validator("local_publication_time")
    @classmethod
    def local_time_has_no_offset(cls, value: time | None) -> time | None:
        if value is not None and value.tzinfo is not None:
            raise ValueError("local_publication_time must be a local wall time.")
        return value


class PublicationScheduleReapproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authorize_automation: bool = False


class PublicationScheduleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    challenge_id: UUID
    scheduled_for: datetime
    local_publication_time: time
    time_zone: str
    missed_publication_grace_minutes: int
    status: ScheduleStatus
    version: int
    approved_version: int
    approved_by_user_profile_id: UUID
    approved_at: datetime
    automation_authorized_by_user_profile_id: UUID | None
    automation_authorized_at: datetime | None
    automation_revoked_at: datetime | None
    created_at: datetime
    updated_at: datetime
