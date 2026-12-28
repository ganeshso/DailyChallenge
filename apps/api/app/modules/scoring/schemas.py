"""Allowlisted settlement request and response contracts."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class SettlementResponse(BaseModel):
    """Sanitized result metadata without participant or answer details."""

    model_config = ConfigDict(from_attributes=True)

    settlement_id: UUID
    challenge_id: UUID
    policy_version: str
    participant_count: int
    answered_count: int
    correct_count: int
    settled_at: datetime
