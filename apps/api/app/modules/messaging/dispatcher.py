"""Explicit, manually invoked outbox delivery outside lifecycle transactions."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.modules.challenges.models import Challenge
from app.modules.groups import repository as group_repository
from app.modules.messaging.contracts import (
    ClosePollRequest,
    ClosePollResult,
    GroupMessageRequest,
    MessageResult,
    PublishPollRequest,
    PublishPollResult,
)
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError
from app.modules.messaging.inbound_repository import acquire_provider_sequence_lock
from app.modules.messaging.lifecycle_service import (
    stage_final_group_explanation_if_ready,
)
from app.modules.messaging.models import (
    MessageOutbox,
    ProviderPollAssociation,
    ProviderPollClosureEvidence,
)
from app.modules.messaging.provider import MessagingProvider
from app.modules.messaging.providers.telegram import (
    TelegramDispatchContext,
    validate_poll_reference,
)
from app.modules.messaging.repository import (
    claim_due_events,
    poll_reference_for_closure,
)
from app.modules.telegram_groups import repository as telegram_group_repository

DEFAULT_RETRY_DELAY_SECONDS = 30


@dataclass(frozen=True, slots=True)
class _ClaimedEvent:
    id: UUID
    challenge_id: UUID
    event_type: str
    idempotency_key: str
    payload: dict[str, Any]
    poll_reference: str | None


@dataclass(frozen=True, slots=True)
class _PublicationCandidate:
    event_id: UUID
    challenge_id: UUID
    learning_group_id: UUID


@dataclass(frozen=True, slots=True)
class _ClaimedTelegramPublication:
    event: _ClaimedEvent
    request: PublishPollRequest
    dispatch_context: TelegramDispatchContext


def dispatch_outbox_events(
    session_factory: sessionmaker[Session],
    provider: MessagingProvider,
    *,
    limit: int = 20,
    _exclude_event_types: tuple[str, ...] = (),
    _telegram_context_dispatch: bool = False,
) -> int:
    """Claim due events, commit, deliver outside SQL transactions, then record.

    Processing rows are never reclaimed automatically. A process interruption
    leaves an operator-visible claim that requires delivery reconciliation.
    """
    if limit < 1:
        return 0
    if (
        getattr(provider, "requires_locked_publication_dispatch", False)
        and not _telegram_context_dispatch
    ):
        return dispatch_telegram_outbox_events(session_factory, provider, limit=limit)
    with session_factory() as session:
        rows = claim_due_events(
            session,
            limit=limit,
            exclude_event_types=_exclude_event_types,
        )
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


def dispatch_telegram_outbox_events(
    session_factory: sessionmaker[Session],
    provider: MessagingProvider,
    *,
    limit: int = 20,
) -> int:
    """Dispatch Telegram events, locking group → mapping → publication before I/O.

    Candidate discovery is read-only. Each publication is then revalidated and
    claimed in a short group-first transaction. Provider calls happen after the
    claim commits. Generic non-publication events keep the existing dispatcher
    path, while publication rows are excluded so they cannot bypass these locks.
    """
    if limit < 1:
        return 0
    ensure_configuration = getattr(provider, "ensure_dispatch_configuration", None)
    if ensure_configuration is not None:
        ensure_configuration()

    processed = 0
    for candidate in _publication_candidates(session_factory, limit=limit):
        claimed, terminal = _claim_telegram_publication(session_factory, candidate)
        if terminal:
            processed += 1
        if claimed is None:
            continue
        processed += 1
        try:
            result = _run_provider(
                provider.publish_poll(  # type: ignore[attr-defined]
                    claimed.request,
                    dispatch_context=claimed.dispatch_context,
                )
            )
        except MessagingProviderError as error:
            _record_failure(session_factory, claimed.event.id, error)
        else:
            _record_success(session_factory, claimed.event.id, result)

    remaining = limit - processed
    if remaining > 0:
        for event_id, challenge_id in _closure_candidates(
            session_factory, limit=remaining
        ):
            claimed = _claim_telegram_closure(session_factory, event_id, challenge_id)
            if claimed is None:
                continue
            processed += 1
            try:
                close_result = _run_provider(
                    provider.close_poll(  # type: ignore[attr-defined]
                        ClosePollRequest(
                            challenge_id=claimed.challenge_id,
                            poll_reference=claimed.poll_reference,
                            idempotency_key=claimed.idempotency_key,
                        )
                    )
                )
            except MessagingProviderError as error:
                _record_failure(session_factory, claimed.id, error)
            else:
                _record_success(session_factory, claimed.id, close_result)

    remaining = limit - processed
    if remaining > 0:
        processed += dispatch_outbox_events(
            session_factory,
            provider,
            limit=remaining,
            _exclude_event_types=("challenge_published", "challenge_closed"),
            _telegram_context_dispatch=True,
        )
    return processed


def _publication_candidates(
    session_factory: sessionmaker[Session], *, limit: int
) -> list[_PublicationCandidate]:
    with session_factory() as session:
        rows = session.execute(
            select(
                MessageOutbox.id,
                MessageOutbox.challenge_id,
                Challenge.learning_group_id,
            )
            .join(Challenge, Challenge.id == MessageOutbox.challenge_id)
            .where(
                MessageOutbox.event_type == "challenge_published",
                MessageOutbox.delivery_status == "pending",
                MessageOutbox.available_at <= datetime.now(UTC),
            )
            .order_by(MessageOutbox.created_at, MessageOutbox.id)
            .limit(limit)
        ).all()
    return [_PublicationCandidate(*row) for row in rows]


def _closure_candidates(
    session_factory: sessionmaker[Session], *, limit: int
) -> list[tuple[UUID, UUID]]:
    """Find the first valid, ready closures without letting blocked rows starve.

    Read pages in deterministic outbox order and validate references before
    returning candidates. Only the later claim transaction can move a row to
    processing; this read-only scan may continue past invalid references.
    """
    publication = MessageOutbox.__table__.alias("sent_publication")
    candidates: list[tuple[UUID, UUID]] = []
    after: tuple[datetime, UUID] | None = None
    page_size = min(max(limit * 2, 32), 128)
    with session_factory() as session:
        while len(candidates) < limit:
            statement = (
                select(
                    MessageOutbox.id,
                    MessageOutbox.challenge_id,
                    MessageOutbox.created_at,
                    publication.c.provider_reference,
                )
                .join(
                    publication,
                    and_(
                        publication.c.challenge_id == MessageOutbox.challenge_id,
                        publication.c.event_type == "challenge_published",
                        publication.c.delivery_status == "sent",
                        publication.c.provider_reference.is_not(None),
                    ),
                )
                .where(
                    MessageOutbox.event_type == "challenge_closed",
                    MessageOutbox.delivery_status == "pending",
                    MessageOutbox.available_at <= datetime.now(UTC),
                    publication.c.provider_reference.like("telegram-poll:v1:%"),
                )
                .order_by(MessageOutbox.created_at, MessageOutbox.id)
                .limit(page_size)
            )
            if after is not None:
                statement = statement.where(
                    or_(
                        MessageOutbox.created_at > after[0],
                        and_(
                            MessageOutbox.created_at == after[0],
                            MessageOutbox.id > after[1],
                        ),
                    )
                )
            rows = session.execute(statement).all()
            if not rows:
                break
            for event_id, challenge_id, _created_at, reference in rows:
                try:
                    validate_poll_reference(reference, challenge_id)
                except MessagingProviderError:
                    continue
                candidates.append((event_id, challenge_id))
                if len(candidates) >= limit:
                    break
            last_row = rows[-1]
            after = (last_row.created_at, last_row.id)
            if len(rows) < page_size:
                break
    return candidates


def _claim_telegram_closure(
    session_factory: sessionmaker[Session], event_id: UUID, challenge_id: UUID
) -> _ClaimedEvent | None:
    """Validate the stored sent-publication reference before claiming closure."""
    with session_factory() as session:
        event = session.scalar(
            select(MessageOutbox)
            .where(
                MessageOutbox.id == event_id,
                MessageOutbox.challenge_id == challenge_id,
                MessageOutbox.event_type == "challenge_closed",
                MessageOutbox.delivery_status == "pending",
                MessageOutbox.available_at <= datetime.now(UTC),
            )
            .with_for_update(skip_locked=True)
        )
        if event is None:
            session.rollback()
            return None

        publication_reference = session.scalar(
            select(MessageOutbox.provider_reference).where(
                MessageOutbox.challenge_id == challenge_id,
                MessageOutbox.event_type == "challenge_published",
                MessageOutbox.delivery_status == "sent",
                MessageOutbox.provider_reference.is_not(None),
            )
        )
        try:
            validate_poll_reference(publication_reference, challenge_id)
        except MessagingProviderError:
            session.rollback()
            return None

        event.delivery_status = "processing"
        event.attempt_count += 1
        event.claimed_at = datetime.now(UTC)
        event.sent_at = None
        session.commit()
        return _ClaimedEvent(
            id=event.id,
            challenge_id=event.challenge_id,
            event_type=event.event_type,
            idempotency_key=event.idempotency_key,
            payload=dict(event.payload),
            poll_reference=publication_reference,
        )


def _claim_telegram_publication(
    session_factory: sessionmaker[Session], candidate: _PublicationCandidate
) -> tuple[_ClaimedTelegramPublication | None, bool]:
    """Lock and revalidate one publication in the global destination order."""
    with session_factory() as session:
        group = group_repository.get_group(
            session, candidate.learning_group_id, for_update=True
        )
        mapping = telegram_group_repository.get_mapping(
            session, candidate.learning_group_id, for_update=True
        )
        challenge = session.scalar(
            select(Challenge).where(Challenge.id == candidate.challenge_id)
        )
        event = session.scalar(
            select(MessageOutbox)
            .where(
                MessageOutbox.id == candidate.event_id,
                MessageOutbox.challenge_id == candidate.challenge_id,
                MessageOutbox.event_type == "challenge_published",
                MessageOutbox.delivery_status == "pending",
                MessageOutbox.available_at <= datetime.now(UTC),
            )
            .with_for_update(skip_locked=True)
        )
        if event is None:
            session.rollback()
            return None, False

        event.attempt_count += 1
        event.claimed_at = None
        event.sent_at = None
        try:
            request = PublishPollRequest.model_validate(event.payload)
        except ValidationError:
            _fail_claim(event, MessagingErrorCode.INVALID_OUTBOX_PAYLOAD)
            session.commit()
            return None, True

        if (
            challenge is None
            or request.challenge_id != event.challenge_id
            or request.idempotency_key != event.idempotency_key
            or request.learning_group_id != candidate.learning_group_id
            or request.question_id != challenge.question_id
            or challenge.learning_group_id != candidate.learning_group_id
        ):
            _fail_claim(event, MessagingErrorCode.INVALID_OUTBOX_PAYLOAD)
            session.commit()
            return None, True

        now = datetime.now(UTC)
        lifecycle_poll = (
            getattr(challenge, "lifecycle_policy_version", "legacy-current-v1")
            == "participation-v1"
        )
        deadline_invalid = lifecycle_poll and (
            request.closes_at != challenge.closes_at
            or (challenge.closes_at - now).total_seconds() < 5
        )
        if (
            challenge.status != "published"
            or (not lifecycle_poll and challenge.closes_at <= now)
            or deadline_invalid
        ):
            _fail_claim(event, MessagingErrorCode.STALE_PUBLICATION)
            session.commit()
            return None, True

        if (
            group is None
            or group.status != "active"
            or mapping is None
            or mapping.registration_status != "active"
        ):
            _fail_claim(event, MessagingErrorCode.CONFIGURATION_ERROR)
            session.commit()
            return None, True

        event.delivery_status = "processing"
        event.claimed_at = now
        session.commit()
        claimed_event = _ClaimedEvent(
            id=event.id,
            challenge_id=event.challenge_id,
            event_type=event.event_type,
            idempotency_key=event.idempotency_key,
            payload=dict(event.payload),
            poll_reference=None,
        )
        return (
            _ClaimedTelegramPublication(
                claimed_event,
                request,
                TelegramDispatchContext(
                    challenge_id=challenge.id,
                    learning_group_id=group.id,
                    chat_id=mapping.telegram_chat_id,
                ),
            ),
            False,
        )


def _fail_claim(event: MessageOutbox, code: MessagingErrorCode) -> None:
    event.delivery_status = "failed"
    event.claimed_at = None
    event.sent_at = None
    event.last_error = code.value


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
) -> PublishPollResult | ClosePollResult | MessageResult:
    if operation == "publish_poll":
        return _run_provider(provider.publish_poll(request))  # type: ignore[arg-type]
    if operation == "send_group_message":
        return _run_provider(provider.send_group_message(request))  # type: ignore[arg-type]
    return _run_provider(provider.close_poll(request))  # type: ignore[arg-type,return-value]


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
    result: PublishPollResult | ClosePollResult | MessageResult,
) -> None:
    if isinstance(result, ClosePollResult):
        _record_poll_closure_success(session_factory, event_id, result)
        return
    with session_factory() as session:
        event_type = session.scalar(
            select(MessageOutbox.event_type).where(MessageOutbox.id == event_id)
        )
    if event_type == "challenge_closed":
        _record_failure(
            session_factory,
            event_id,
            MessagingProviderError(MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME),
        )
        return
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
        _apply_success_in_session(session, event, result)


def _record_poll_closure_success(
    session_factory: sessionmaker[Session], event_id: UUID, result: ClosePollResult
) -> None:
    """Persist stopPoll confirmation with the original association atomically."""
    with session_factory() as session:
        challenge_id = session.scalar(
            select(MessageOutbox.challenge_id).where(
                MessageOutbox.id == event_id,
                MessageOutbox.event_type == "challenge_closed",
                MessageOutbox.delivery_status == "processing",
            )
        )
        policy_version = (
            session.scalar(
                select(Challenge.lifecycle_policy_version).where(
                    Challenge.id == challenge_id
                )
            )
            if challenge_id is not None
            else None
        )
        publication_reference = (
            session.scalar(
                select(MessageOutbox.provider_reference).where(
                    MessageOutbox.challenge_id == challenge_id,
                    MessageOutbox.event_type == "challenge_published",
                    MessageOutbox.delivery_status == "sent",
                    MessageOutbox.provider_reference.is_not(None),
                )
            )
            if challenge_id is not None
            else None
        )
        original_poll = None
        if challenge_id is not None:
            original_poll = session.execute(
                select(
                    ProviderPollAssociation.id,
                    ProviderPollAssociation.challenge_id,
                    ProviderPollAssociation.provider,
                    ProviderPollAssociation.provider_account_id,
                    ProviderPollAssociation.provider_poll_id,
                    ProviderPollAssociation.provider_chat_id,
                    ProviderPollAssociation.provider_message_id,
                )
                .join(
                    MessageOutbox,
                    MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
                )
                .where(
                    ProviderPollAssociation.challenge_id == challenge_id,
                    MessageOutbox.challenge_id == challenge_id,
                    MessageOutbox.event_type == "challenge_published",
                    MessageOutbox.delivery_status == "sent",
                    MessageOutbox.provider_reference == result.poll_reference,
                )
            ).first()

    if (
        challenge_id is None
        or publication_reference != result.poll_reference
        or result.closed is not True
        or (policy_version == "participation-v1" and original_poll is None)
    ):
        _record_failure(
            session_factory,
            event_id,
            MessagingProviderError(MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME),
        )
        return
    if original_poll is not None and original_poll.provider == "telegram":
        try:
            reference = validate_poll_reference(
                result.poll_reference, original_poll.challenge_id
            )
        except MessagingProviderError as error:
            _record_failure(session_factory, event_id, error)
            return
        if (
            str(reference.bot_id) != original_poll.provider_account_id
            or reference.poll_id != original_poll.provider_poll_id
            or str(reference.chat_id) != original_poll.provider_chat_id
            or str(reference.message_id) != original_poll.provider_message_id
        ):
            _record_failure(
                session_factory,
                event_id,
                MessagingProviderError(MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME),
            )
            return

    with session_factory.begin() as session:
        if original_poll is not None:
            acquire_provider_sequence_lock(
                session,
                provider=original_poll.provider,
                provider_account_id=original_poll.provider_account_id,
            )
        challenge = session.scalar(
            select(Challenge)
            .where(Challenge.id == challenge_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        event = session.scalar(
            select(MessageOutbox)
            .where(
                MessageOutbox.id == event_id,
                MessageOutbox.challenge_id == challenge_id,
                MessageOutbox.event_type == "challenge_closed",
                MessageOutbox.delivery_status == "processing",
            )
            .with_for_update()
        )
        association = None
        if original_poll is not None:
            association = session.scalar(
                select(ProviderPollAssociation)
                .join(
                    MessageOutbox,
                    MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
                )
                .where(
                    ProviderPollAssociation.id == original_poll.id,
                    ProviderPollAssociation.challenge_id == challenge_id,
                    MessageOutbox.challenge_id == challenge_id,
                    MessageOutbox.event_type == "challenge_published",
                    MessageOutbox.delivery_status == "sent",
                    MessageOutbox.provider_reference == result.poll_reference,
                )
            )
        publication_is_original = (
            session.scalar(
                select(MessageOutbox.id).where(
                    MessageOutbox.challenge_id == challenge_id,
                    MessageOutbox.event_type == "challenge_published",
                    MessageOutbox.delivery_status == "sent",
                    MessageOutbox.provider_reference == result.poll_reference,
                )
            )
            is not None
        )
        if event is None:
            return
        if (
            challenge is None
            or not publication_is_original
            or (
                challenge.lifecycle_policy_version == "participation-v1"
                and association is None
            )
        ):
            event.delivery_status = "failed"
            event.claimed_at = None
            event.sent_at = None
            event.last_error = MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME.value
            return
        event.provider_reference = result.poll_reference
        session.flush()
        if challenge.lifecycle_policy_version == "participation-v1":
            session.add(
                ProviderPollClosureEvidence(
                    challenge_id=challenge.id,
                    provider_poll_association_id=association.id,
                    evidence_source="stop_poll_result",
                    close_outbox_id=event.id,
                )
            )
            session.flush()
        event.delivery_status = "sent"
        event.claimed_at = None
        event.sent_at = datetime.now(UTC)
        event.last_error = None
        session.flush()
        stage_final_group_explanation_if_ready(session, challenge)


def _apply_success_in_session(
    session: Session,
    event: MessageOutbox,
    result: PublishPollResult | MessageResult | None,
) -> None:
    """Atomically persist publication association and successful outbox state."""
    if event.event_type == "challenge_published":
        if not isinstance(result, PublishPollResult):
            _record_ambiguous_publication(event, None)
            return
        try:
            request = PublishPollRequest.model_validate(event.payload)
            if tuple(option.option_id for option in request.options) != (
                result.option_id_order
            ):
                raise ValueError("publication_option_order_mismatch")
            if not set(result.provider_option_id_map.values()) <= set(
                result.option_id_order
            ):
                raise ValueError("publication_option_map_mismatch")
            if result.provider == "telegram":
                if len(result.provider_option_id_map) != len(
                    result.option_id_order
                ) or set(result.provider_option_id_map.values()) != set(
                    result.option_id_order
                ):
                    raise ValueError("publication_persistent_option_ids_missing")
                reference = validate_poll_reference(
                    result.poll_reference, event.challenge_id
                )
                if (
                    str(reference.bot_id) != result.provider_account_id
                    or reference.poll_id != result.provider_poll_id
                    or str(reference.chat_id) != result.provider_chat_id
                    or str(reference.message_id) != result.provider_message_id
                ):
                    raise ValueError("publication_reference_mismatch")
            association = ProviderPollAssociation(
                challenge_id=event.challenge_id,
                publication_outbox_id=event.id,
                provider=result.provider,
                provider_account_id=result.provider_account_id,
                provider_poll_id=result.provider_poll_id,
                provider_chat_id=result.provider_chat_id,
                provider_message_id=result.provider_message_id,
                option_id_order=[
                    str(option_id) for option_id in result.option_id_order
                ],
                provider_option_id_map={
                    provider_id: str(option_id)
                    for provider_id, option_id in result.provider_option_id_map.items()
                },
            )
            with session.begin_nested():
                session.add(association)
                session.flush()
        except (MessagingProviderError, ValueError, ValidationError):
            _record_ambiguous_publication(event, result.poll_reference)
            return
        except IntegrityError:
            _record_ambiguous_publication(event, result.poll_reference)
            return
    event.delivery_status = "sent"
    event.claimed_at = None
    event.sent_at = datetime.now(UTC)
    event.last_error = None
    if isinstance(result, PublishPollResult):
        event.provider_reference = result.poll_reference


def _record_ambiguous_publication(
    event: MessageOutbox, provider_reference: str | None
) -> None:
    """Block automatic retry when delivery succeeded without safe correlation."""
    event.delivery_status = "failed"
    event.claimed_at = None
    event.sent_at = None
    event.provider_reference = provider_reference
    event.last_error = MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME.value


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
