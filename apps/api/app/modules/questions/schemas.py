"""Validated question-bank requests and explicit staff/student-safe responses."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Difficulty = Literal["easy", "medium", "hard"]
QuestionStatus = Literal["draft", "in_review", "published", "archived"]


def _nonblank(value: str, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be blank.")
    return normalized


class QuestionOptionInput(BaseModel):
    """One answer option supplied with an atomic question write."""

    model_config = ConfigDict(extra="forbid")

    option_text: str
    display_order: int = Field(ge=1, le=32767)
    is_correct: bool = False

    @field_validator("option_text")
    @classmethod
    def normalize_option_text(cls, value: str) -> str:
        return _nonblank(value, "Option text")


def _validate_option_inputs(options: list[QuestionOptionInput]) -> None:
    orders = [option.display_order for option in options]
    if len(orders) != len(set(orders)):
        raise ValueError("Option display orders must be unique.")
    if sum(option.is_correct for option in options) > 1:
        raise ValueError("At most one option may be marked correct.")


class QuestionCreate(BaseModel):
    """Create a new draft question and its initial options."""

    model_config = ConfigDict(extra="forbid")

    topic_id: UUID
    academic_class_id: UUID
    question_text: str
    difficulty: Difficulty
    explanation: str | None = None
    options: list[QuestionOptionInput] = Field(default_factory=list)

    @field_validator("question_text")
    @classmethod
    def normalize_question_text(cls, value: str) -> str:
        return _nonblank(value, "Question text")

    @field_validator("explanation")
    @classmethod
    def normalize_explanation(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_options(self) -> "QuestionCreate":
        _validate_option_inputs(self.options)
        return self


class QuestionUpdate(BaseModel):
    """Patch editable question content; supplied options replace all options."""

    model_config = ConfigDict(extra="forbid")

    topic_id: UUID | None = None
    academic_class_id: UUID | None = None
    question_text: str | None = None
    difficulty: Difficulty | None = None
    explanation: str | None = None
    options: list[QuestionOptionInput] | None = None

    @field_validator("question_text")
    @classmethod
    def normalize_question_text(cls, value: str | None) -> str | None:
        return None if value is None else _nonblank(value, "Question text")

    @field_validator("explanation")
    @classmethod
    def normalize_explanation(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_patch(self) -> "QuestionUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one question field must be provided.")
        for field_name in (
            "topic_id",
            "academic_class_id",
            "question_text",
            "difficulty",
            "options",
        ):
            if (
                field_name in self.model_fields_set
                and getattr(self, field_name) is None
            ):
                raise ValueError(f"{field_name} cannot be null.")
        if self.options is not None:
            _validate_option_inputs(self.options)
        return self


class QuestionStatusUpdate(BaseModel):
    """Request the next question lifecycle state."""

    model_config = ConfigDict(extra="forbid")

    status: QuestionStatus


class StaffQuestionOptionResponse(BaseModel):
    """Answer option with its correctness flag for authorized staff."""

    id: UUID
    option_text: str
    display_order: int
    is_correct: bool


class StaffQuestionResponse(BaseModel):
    """Explicit staff question response including the answer key."""

    id: UUID
    topic_id: UUID
    academic_class_id: UUID
    question_text: str
    difficulty: Difficulty
    explanation: str | None
    status: QuestionStatus
    created_by_user_profile_id: UUID | None
    created_at: datetime
    updated_at: datetime
    options: list[StaffQuestionOptionResponse]


class StudentSafeOptionResponse(BaseModel):
    """Reusable student-safe option contract without answer-key fields."""

    id: UUID
    option_text: str
    display_order: int


class StudentSafeQuestionResponse(BaseModel):
    """Reusable student-safe question contract without explanations or keys."""

    id: UUID
    question_text: str
    options: list[StudentSafeOptionResponse]
