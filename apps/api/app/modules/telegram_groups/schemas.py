"""Strict public request and response schemas for Telegram mapping management."""

from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class TelegramMappingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    telegram_chat_id: int = Field(ge=-(2**63), le=2**63 - 1)

    @model_validator(mode="after")
    def nonzero_chat_id(self) -> Self:
        if self.telegram_chat_id == 0:
            raise ValueError("Telegram chat identifier must not be zero.")
        return self


class TelegramMappingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    learning_group_id: UUID
    telegram_chat_id: int
    registration_status: str
    created_at: datetime
    updated_at: datetime
