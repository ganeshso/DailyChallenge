"""Validated, provider-neutral messaging requests and results."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
DisplayOrder = Annotated[int, Field(strict=True, ge=1, le=32767)]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PollOption(_Contract):
    """Student-visible poll option; correctness metadata is not accepted."""

    option_id: UUID
    text: NonBlank
    display_order: DisplayOrder


class PublishPollRequest(_Contract):
    """Allowlisted question content used to publish an open poll."""

    challenge_id: UUID
    learning_group_id: UUID
    question_id: UUID
    question_text: NonBlank
    closes_at: datetime | None = None
    options: tuple[PollOption, ...] = Field(min_length=2)
    idempotency_key: NonBlank

    @field_validator("closes_at")
    @classmethod
    def require_aware_close_time(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("Poll close time must include a timezone.")
        return value.astimezone(UTC) if value is not None else None

    @field_validator("options")
    @classmethod
    def order_and_validate_options(
        cls, options: tuple[PollOption, ...]
    ) -> tuple[PollOption, ...]:
        ids = [option.option_id for option in options]
        orders = [option.display_order for option in options]
        if len(ids) != len(set(ids)):
            raise ValueError("Poll option identifiers must be unique.")
        if len(orders) != len(set(orders)):
            raise ValueError("Poll display orders must be unique.")
        return tuple(sorted(options, key=lambda option: option.display_order))


class PublishPollResult(_Contract):
    poll_reference: NonBlank
    provider: NonBlank
    provider_account_id: NonBlank
    provider_poll_id: NonBlank
    provider_chat_id: NonBlank
    provider_message_id: NonBlank
    option_id_order: tuple[UUID, ...] = Field(min_length=2, max_length=12)
    provider_option_id_map: dict[NonBlank, UUID] = Field(default_factory=dict)
    deduplicated: bool = False

    @field_validator("option_id_order")
    @classmethod
    def unique_option_order(cls, value: tuple[UUID, ...]) -> tuple[UUID, ...]:
        if len(value) != len(set(value)):
            raise ValueError("Poll option order must contain unique identifiers.")
        return value

    @field_validator("provider_option_id_map")
    @classmethod
    def unique_provider_option_targets(cls, value: dict[str, UUID]) -> dict[str, UUID]:
        if len(value.values()) != len(set(value.values())):
            raise ValueError("Provider option IDs must map to unique options.")
        return value


class ClosePollRequest(_Contract):
    challenge_id: UUID
    poll_reference: NonBlank
    idempotency_key: NonBlank


class ClosePollResult(_Contract):
    poll_reference: NonBlank
    closed: bool = True
    deduplicated: bool = False


class GroupMessageRequest(_Contract):
    challenge_id: UUID
    learning_group_id: UUID
    text: NonBlank
    idempotency_key: NonBlank


class PrivateMessageRequest(_Contract):
    challenge_id: UUID
    student_id: UUID
    text: NonBlank
    idempotency_key: NonBlank


class PrivateMessageDispatchContext(_Contract):
    """Captured verified recipient route; never stored in an outbox payload."""

    provider: NonBlank
    provider_account_id: NonBlank
    recipient_id: NonBlank


class MessageResult(_Contract):
    message_reference: NonBlank
    deduplicated: bool = False


MessagingRequest = (
    PublishPollRequest | ClosePollRequest | GroupMessageRequest | PrivateMessageRequest
)
MessagingResult = PublishPollResult | ClosePollResult | MessageResult
