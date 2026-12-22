"""Queries used in group-first Telegram mapping transactions."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.challenges.models import Challenge
from app.modules.messaging.models import MessageOutbox
from app.modules.telegram_groups.models import TelegramGroupMapping


def get_mapping(
    session: Session, group_id: UUID, *, for_update: bool = False
) -> TelegramGroupMapping | None:
    statement = select(TelegramGroupMapping).where(
        TelegramGroupMapping.learning_group_id == group_id
    )
    if for_update:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    return session.scalar(statement)


def lock_outstanding_publications(
    session: Session, group_id: UUID
) -> list[MessageOutbox]:
    """Lock unresolved publication rows after caller locks group then mapping."""
    statement = (
        select(MessageOutbox)
        .join(Challenge, Challenge.id == MessageOutbox.challenge_id)
        .where(
            Challenge.learning_group_id == group_id,
            MessageOutbox.event_type == "challenge_published",
            (MessageOutbox.delivery_status.in_(("pending", "processing")))
            | (
                (MessageOutbox.delivery_status == "failed")
                & (MessageOutbox.last_error == "unknown_delivery_outcome")
            ),
        )
        .order_by(MessageOutbox.id)
        .with_for_update(of=MessageOutbox)
    )
    return list(session.scalars(statement).all())
