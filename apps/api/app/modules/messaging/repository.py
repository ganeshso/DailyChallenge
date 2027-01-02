"""Persistence helpers for challenge message outbox events."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Select, exists, select, update
from sqlalchemy.orm import Session

from app.modules.messaging.models import MessageOutbox


def add_event(
    session: Session,
    *,
    challenge_id: UUID,
    event_type: str,
    idempotency_key: str,
    payload: dict[str, object],
    provider_poll_association_id: UUID | None = None,
    student_id: UUID | None = None,
    finalization_id: UUID | None = None,
) -> MessageOutbox:
    event = MessageOutbox(
        challenge_id=challenge_id,
        provider_poll_association_id=provider_poll_association_id,
        student_id=student_id,
        finalization_id=finalization_id,
        event_type=event_type,
        idempotency_key=idempotency_key,
        payload=payload,
    )
    session.add(event)
    session.flush()
    return event


def due_event_statement(
    *, limit: int, exclude_event_types: tuple[str, ...] = ()
) -> Select[tuple[MessageOutbox]]:
    published = MessageOutbox.__table__.alias("published_outbox")
    publication_ready = exists(
        select(published.c.id).where(
            published.c.challenge_id == MessageOutbox.challenge_id,
            published.c.event_type == "challenge_published",
            published.c.delivery_status == "sent",
            published.c.provider_reference.is_not(None),
        )
    )
    statement = (
        select(MessageOutbox)
        .where(
            MessageOutbox.delivery_status == "pending",
            MessageOutbox.available_at <= datetime.now(UTC),
            # DC-81 owns both staged group-message event deliveries.
            MessageOutbox.event_type.not_in(
                (
                    "participation_threshold_reached",
                    "final_group_explanation",
                    "private_incorrect_explanation",
                    "private_correct_congratulations",
                )
            ),
            ((MessageOutbox.event_type != "challenge_closed") | publication_ready),
        )
        .order_by(MessageOutbox.created_at, MessageOutbox.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    if exclude_event_types:
        statement = statement.where(
            MessageOutbox.event_type.not_in(exclude_event_types)
        )
    return statement


def claim_due_events(
    session: Session,
    *,
    limit: int,
    exclude_event_types: tuple[str, ...] = (),
    candidate_ids: tuple[UUID, ...] = (),
) -> list[MessageOutbox]:
    if limit < 1:
        return []
    statement = due_event_statement(
        limit=limit, exclude_event_types=exclude_event_types
    )
    if candidate_ids:
        statement = statement.where(MessageOutbox.id.in_(candidate_ids))
    events = list(session.scalars(statement).all())
    claimed_at = datetime.now(UTC)
    for event in events:
        event.delivery_status = "processing"
        event.attempt_count += 1
        event.claimed_at = claimed_at
        event.sent_at = None
    return events


def poll_reference_for_closure(session: Session, event: MessageOutbox) -> str | None:
    return session.scalar(
        select(MessageOutbox.provider_reference).where(
            MessageOutbox.challenge_id == event.challenge_id,
            MessageOutbox.event_type == "challenge_published",
            MessageOutbox.delivery_status == "sent",
            MessageOutbox.provider_reference.is_not(None),
        )
    )


def suppress_pending_participation_encouragement(
    session: Session, challenge_id: UUID
) -> int:
    """Retain a pending DC-79 intent as suppressed when the challenge closes."""
    result = session.execute(
        update(MessageOutbox)
        .where(
            MessageOutbox.challenge_id == challenge_id,
            MessageOutbox.event_type == "participation_threshold_reached",
            MessageOutbox.delivery_status == "pending",
        )
        .values(
            delivery_status="failed",
            claimed_at=None,
            sent_at=None,
            last_error="suppressed_after_challenge_close",
        )
    )
    return result.rowcount or 0
