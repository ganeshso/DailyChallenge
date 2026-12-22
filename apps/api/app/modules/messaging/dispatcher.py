"""Explicit, manually invoked outbox delivery outside lifecycle transactions."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.messaging.contracts import (
    ClosePollRequest,
    GroupMessageRequest,
    MessageResult,
    PublishPollRequest,
    PublishPollResult,
)
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError
from app.modules.messaging.models import MessageOutbox
from app.modules.messaging.provider import MessagingProvider
from app.modules.messaging.repository import (
    claim_due_events,
    poll_reference_for_closure,
)

DEFAULT_RETRY_DELAY_SECONDS = 30


@dataclass(frozen=True, slots=True)
class _ClaimedEvent:
    id: UUID
    challenge_id: UUID
    event_type: str
    idempotency_key: str
    payload: dict[str, Any]
    poll_reference: str | None


def dispatch_outbox_events(
    session_factory: sessionmaker[Session],
    provider: MessagingProvider,
    *,
    limit: int = 20,
) -> int:
    """Claim due events, commit, deliver outside SQL transactions, then record.

    Processing rows are never reclaimed automatically. A process interruption
    leaves an operator-visible claim that requires delivery reconciliation.
    """
    if limit < 1:
        return 0
    with session_factory() as session:
        rows = claim_due_events(session, limit=limit)
        claimed: list[_ClaimedEvent] = []
        for row in rows:
            claimed.append(
                _ClaimedEvent(
                    id=row.id,
                    challenge_id=row.challenge_id,
                    event_type=row.event_type,
                    idempotency_key=row.idempotency_key,
                    payload=dict(row.payload),
                    poll_reference=(
                        poll_reference_for_closure(session, row)
                        if row.event_type == "challenge_closed"
                        else None
                    ),
                )
            )
        session.commit()

    for event in claimed:
        try:
            operation, request = _prepare_delivery(event)
        except (ValidationError, ValueError):
            _record_failure(
                session_factory,
                event.id,
                MessagingProviderError(MessagingErrorCode.INVALID_OUTBOX_PAYLOAD),
            )
            continue
        try:
            result = _deliver(provider, operation, request)
        except MessagingProviderError as error:
            _record_failure(session_factory, event.id, error)
        else:
            _record_success(session_factory, event.id, result)
    return len(claimed)


def _prepare_delivery(
    event: _ClaimedEvent,
) -> tuple[str, PublishPollRequest | GroupMessageRequest | ClosePollRequest]:
    if event.event_type == "challenge_published":
        return "publish_poll", PublishPollRequest.model_validate(event.payload)
    if event.event_type == "threshold_reached":
        return "send_group_message", GroupMessageRequest.model_validate(event.payload)
    if event.event_type == "challenge_closed":
        if event.poll_reference is None:
            raise MessagingProviderError(MessagingErrorCode.UNKNOWN_POLL_REFERENCE)
        request = ClosePollRequest(
            challenge_id=event.challenge_id,
            poll_reference=event.poll_reference,
            idempotency_key=event.idempotency_key,
        )
        return "close_poll", request
    raise ValueError("Unsupported outbox event type.")


def _deliver(
    provider: MessagingProvider,
    operation: str,
    request: PublishPollRequest | GroupMessageRequest | ClosePollRequest,
) -> PublishPollResult | MessageResult | None:
    if operation == "publish_poll":
        return _run_provider(provider.publish_poll(request))  # type: ignore[arg-type]
    if operation == "send_group_message":
        return _run_provider(provider.send_group_message(request))  # type: ignore[arg-type]
    _run_provider(provider.close_poll(request))  # type: ignore[arg-type]
    return None


def _run_provider(awaitable: Any) -> Any:
    """Run one async provider operation from the synchronous manual dispatcher."""
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    raise RuntimeError("The synchronous outbox dispatcher cannot run in an event loop.")


def _record_success(
    session_factory: sessionmaker[Session],
    event_id: UUID,
    result: PublishPollResult | MessageResult | None,
) -> None:
    with session_factory.begin() as session:
        event = session.scalar(
            select(MessageOutbox)
            .where(
                MessageOutbox.id == event_id,
                MessageOutbox.delivery_status == "processing",
            )
            .with_for_update()
        )
        if event is None:
            return
        event.delivery_status = "sent"
        event.claimed_at = None
        event.sent_at = datetime.now(UTC)
        event.last_error = None
        if isinstance(result, PublishPollResult):
            event.provider_reference = result.poll_reference


def _record_failure(
    session_factory: sessionmaker[Session],
    event_id: UUID,
    error: MessagingProviderError,
) -> None:
    with session_factory.begin() as session:
        event = session.scalar(
            select(MessageOutbox)
            .where(
                MessageOutbox.id == event_id,
                MessageOutbox.delivery_status == "processing",
            )
            .with_for_update()
        )
        if event is None:
            return
        event.delivery_status = "pending" if error.retryable else "failed"
        event.claimed_at = None
        event.sent_at = None
        event.last_error = error.code.value
        if error.retryable:
            delay = (
                error.retry_after_seconds
                if error.retry_after_seconds is not None
                else DEFAULT_RETRY_DELAY_SECONDS
            )
            event.available_at = datetime.now(UTC) + timedelta(seconds=delay)
