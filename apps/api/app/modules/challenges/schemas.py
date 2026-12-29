"""Allowlisted request and response schemas for challenge management."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ChallengeStatus = Literal["draft", "published", "closed", "cancelled"]
DEFAULT_CHALLENGE_TIME_ZONE = "Asia/Kolkata"
DEFAULT_LIFECYCLE_SETTINGS = {
    "poll_duration_minutes": 240,
    "answer_revision_minutes": 5,
    "participation_threshold_percent": 60,
    "participation_evaluation_delay_minutes": 60,
    "private_explanation_delay_minutes": 60,
    "early_completion_threshold_percent": 100,
}


class ChallengeCreate(BaseModel):
    """Create a draft challenge; creator and lifecycle are server controlled."""

    model_config = ConfigDict(extra="forbid")

    learning_group_id: UUID
    question_id: UUID
    challenge_date: date
    time_zone: str = DEFAULT_CHALLENGE_TIME_ZONE
    closes_at: datetime | None = None
    poll_duration_minutes: int = Field(default=240, ge=1, le=600, strict=True)
    answer_revision_minutes: int = Field(default=5, ge=1, le=60, strict=True)
    participation_threshold_percent: int = Field(default=60, ge=1, le=100, strict=True)
    participation_evaluation_delay_minutes: int = Field(
        default=60, ge=1, le=600, strict=True
    )
    private_explanation_delay_minutes: int = Field(
        default=60, ge=1, le=600, strict=True
    )
    early_completion_threshold_percent: int = Field(
        default=100, ge=1, le=100, strict=True
    )

    @field_validator("time_zone")
    @classmethod
    def normalize_time_zone(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Time zone is required.")
        return normalized


class ChallengeUpdate(BaseModel):
    """Patch draft content without lifecycle or audit fields."""

    model_config = ConfigDict(extra="forbid")

    learning_group_id: UUID | None = None
    question_id: UUID | None = None
    challenge_date: date | None = None
    time_zone: str | None = None
    closes_at: datetime | None = None
    poll_duration_minutes: int | None = Field(default=None, ge=1, le=600, strict=True)
    answer_revision_minutes: int | None = Field(default=None, ge=1, le=60, strict=True)
    participation_threshold_percent: int | None = Field(
        default=None, ge=1, le=100, strict=True
    )
    participation_evaluation_delay_minutes: int | None = Field(
        default=None, ge=1, le=600, strict=True
    )
    private_explanation_delay_minutes: int | None = Field(
        default=None, ge=1, le=600, strict=True
    )
    early_completion_threshold_percent: int | None = Field(
        default=None, ge=1, le=100, strict=True
    )

    @field_validator("time_zone")
    @classmethod
    def normalize_time_zone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Time zone is required.")
        return normalized

    @model_validator(mode="after")
    def validate_patch(self) -> "ChallengeUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one challenge field must be provided.")
        for field_name in (
            "learning_group_id",
            "question_id",
            "challenge_date",
            "time_zone",
            "closes_at",
            *DEFAULT_LIFECYCLE_SETTINGS,
        ):
            if (
                field_name in self.model_fields_set
                and getattr(self, field_name) is None
            ):
                raise ValueError(f"{field_name} cannot be null.")
        return self


class ChallengeResponse(BaseModel):
    """Explicit staff challenge fields without question or answer-key content."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    learning_group_id: UUID
    question_id: UUID
    created_by_user_profile_id: UUID
    challenge_date: date
    time_zone: str
    status: ChallengeStatus
    closes_at: datetime
    lifecycle_policy_version: str
    poll_duration_minutes: int | None
    answer_revision_minutes: int | None
    participation_threshold_percent: int | None
    participation_evaluation_delay_minutes: int | None
    private_explanation_delay_minutes: int | None
    early_completion_threshold_percent: int | None
    eligible_participant_count: int | None
    participation_required_count: int | None
    early_completion_required_count: int | None
    published_at: datetime | None
    closed_at: datetime | None
    created_at: datetime
    updated_at: datetime
