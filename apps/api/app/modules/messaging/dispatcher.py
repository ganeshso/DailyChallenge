"""Explicit, manually invoked outbox delivery outside lifecycle transactions."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.modules.automation import runtime as automation_runtime
from app.modules.automation.cursors import advance_candidate_cursor
from app.modules.automation.models import AutomationStageCursor
from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.groups import repository as group_repository
from app.modules.messaging.contracts import (
    ClosePollRequest,
    ClosePollResult,
    GroupMessageRequest,
    MessageResult,
    PrivateMessageDispatchContext,
    PrivateMessageRequest,
    PublishPollRequest,
    PublishPollResult,
)
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError
from app.modules.messaging.finalization_service import (
    PARTICIPATION_ENCOURAGEMENT_TEXT,
    _participation_encouragement_is_due,
)
from app.modules.messaging.identity_models import StudentExternalIdentity
from app.modules.messaging.inbound_repository import acquire_provider_sequence_lock
from app.modules.messaging.lifecycle_service import (
    _normalize_published_explanation,
    stage_final_group_explanation_if_ready,
)
from app.modules.messaging.models import (
    ChallengeResponseFinalization,
    ChallengeResponseHistory,
    MessageOutbox,
    MessagingInboundUpdate,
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
from app.modules.questions.models import Question, QuestionOption
from app.modules.scoring.models import (
    ChallengeScoreSettlement,
    PointTransaction,
    StudentBadge,
)
from app.modules.students.models import Student
from app.modules.telegram_groups import repository as telegram_group_repository

DEFAULT_RETRY_DELAY_SECONDS = 30
GROUP_MESSAGE_RETRY_DELAYS_SECONDS = (60, 300, 900, 3600)
GROUP_MESSAGE_MAX_ATTEMPTS = 5
GROUP_MESSAGE_EVENT_TYPES = (
    "participation_threshold_reached",
    "final_group_explanation",
)
PRIVATE_MESSAGE_EVENT_TYPES = (
    "private_incorrect_explanation",
    "private_correct_congratulations",
)
MAX_AUTOMATION_CANDIDATES_PER_FAMILY = 100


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


@dataclass(frozen=True, slots=True)
class _ClaimedTelegramGroupMessage:
    event: _ClaimedEvent
    request: GroupMessageRequest
    dispatch_context: TelegramDispatchContext


@dataclass(frozen=True, slots=True)
class _GroupMessageCandidate:
    event_id: UUID
    challenge_id: UUID
    learning_group_id: UUID


@dataclass(frozen=True, slots=True)
class _PrivateMessageCandidate:
    event_id: UUID
    challenge_id: UUID
    student_id: UUID


@dataclass(frozen=True, slots=True)
class _ClaimedTelegramPrivateMessage:
    event: _ClaimedEvent
    request: PrivateMessageRequest
    dispatch_context: PrivateMessageDispatchContext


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
    max_candidates_per_family: int | None = None,
    max_provider_attempts: int | None = None,
    family_order: tuple[str, ...] | None = None,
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

    if max_provider_attempts is not None:
        return _dispatch_automation_bounded(
            session_factory,
            provider,
            candidate_limit=min(
                MAX_AUTOMATION_CANDIDATES_PER_FAMILY,
                max_candidates_per_family or MAX_AUTOMATION_CANDIDATES_PER_FAMILY,
            ),
            attempt_limit=max_provider_attempts,
            family_order=family_order,
        )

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
        for candidate in _group_message_candidates(session_factory):
            if processed >= limit:
                break
            claimed = _claim_telegram_group_message(session_factory, candidate)
            if claimed is None:
                continue
            processed += 1
            try:
                result = _run_provider(
                    provider.send_group_message(  # type: ignore[attr-defined]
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
        for candidate in _private_message_candidates(session_factory):
            if processed >= limit:
                break
            claimed = _claim_telegram_private_message(session_factory, candidate)
            if claimed is None:
                continue
            processed += 1
            try:
                result = _run_provider(
                    provider.send_private_message(  # type: ignore[attr-defined]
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


def _dispatch_automation_bounded(
    session_factory: sessionmaker[Session],
    provider: MessagingProvider,
    *,
    candidate_limit: int,
    attempt_limit: int,
    family_order: tuple[str, ...] | None,
) -> int:
    """Automation dispatcher: inspect bounded families and attempt at most N."""
    families = family_order or ("publication", "closure", "group", "private", "other")
    attempted = 0
    family_keys = {
        "publication": (MessageOutbox.event_type == "challenge_published"),
        "closure": (MessageOutbox.event_type == "challenge_closed"),
        "group": MessageOutbox.event_type.in_(GROUP_MESSAGE_EVENT_TYPES),
        "private": MessageOutbox.event_type.in_(PRIVATE_MESSAGE_EVENT_TYPES),
        "other": MessageOutbox.event_type.not_in(
            (
                "challenge_published",
                "challenge_closed",
                *GROUP_MESSAGE_EVENT_TYPES,
                *PRIVATE_MESSAGE_EVENT_TYPES,
            )
        ),
    }
    for family in families:
        if attempted >= attempt_limit:
            break
        if family not in family_keys:
            continue
        automation_runtime.check_new_work_window(reserve_seconds=15)
        ordered_ids = _automation_event_ids(
            session_factory,
            family,
            family_keys[family],
            candidate_limit,
        )
        if family == "publication":
            candidates = _publication_candidates(
                session_factory,
                limit=candidate_limit,
                candidate_ids=tuple(ordered_ids),
            )
        elif family == "closure":
            candidates = _closure_candidates(
                session_factory,
                limit=candidate_limit,
                candidate_ids=tuple(ordered_ids),
            )
        elif family == "group":
            candidates = _group_message_candidates(
                session_factory,
                limit=candidate_limit,
                candidate_ids=tuple(ordered_ids),
            )
        elif family == "private":
            candidates = _private_message_candidates(
                session_factory,
                limit=candidate_limit,
                candidate_ids=tuple(ordered_ids),
            )
        else:
            candidates = []
        candidate_order = {
            event_id: index for index, event_id in enumerate(ordered_ids)
        }
        if family == "closure":
            candidates.sort(key=lambda candidate: candidate_order[candidate[0]])
        elif family != "other":
            candidates.sort(key=lambda candidate: candidate_order[candidate.event_id])
        if family == "publication":
            candidate_by_id = {
                candidate.event_id: candidate for candidate in candidates
            }
            for event_id in ordered_ids:
                automation_runtime.check_new_work_window(reserve_seconds=15)
                candidate = candidate_by_id.get(event_id)
                if candidate is None:
                    _advance_outbox_candidate(session_factory, family, event_id)
                    continue
                claimed, _terminal = _claim_telegram_publication(
                    session_factory, candidate, automation=True
                )
                if claimed is None:
                    _advance_outbox_candidate(session_factory, family, event_id)
                    continue
                attempted += 1
                _ensure_unsubmitted_claim_has_delivery_budget(
                    session_factory, claimed.event.id
                )
                try:
                    result = _run_provider(
                        provider.publish_poll(  # type: ignore[attr-defined]
                            claimed.request,
                            dispatch_context=claimed.dispatch_context,
                        )
                    )
                except MessagingProviderError as error:
                    _record_automation_failure(session_factory, claimed.event.id, error)
                else:
                    _record_automation_success(
                        session_factory, claimed.event.id, result
                    )
                _advance_outbox_candidate(session_factory, family, event_id)
                break
        elif family == "closure":
            candidate_by_id = dict(candidates)
            for event_id in ordered_ids:
                automation_runtime.check_new_work_window(reserve_seconds=15)
                challenge_id = candidate_by_id.get(event_id)
                if challenge_id is None:
                    _advance_outbox_candidate(session_factory, family, event_id)
                    continue
                claimed = _claim_telegram_closure(
                    session_factory, event_id, challenge_id, automation=True
                )
                if claimed is None:
                    _advance_outbox_candidate(session_factory, family, event_id)
                    continue
                attempted += 1
                _ensure_unsubmitted_claim_has_delivery_budget(
                    session_factory, claimed.id
                )
                try:
                    result = _run_provider(
                        provider.close_poll(  # type: ignore[attr-defined]
                            ClosePollRequest(
                                challenge_id=claimed.challenge_id,
                                poll_reference=claimed.poll_reference,
                                idempotency_key=claimed.idempotency_key,
                            )
                        )
                    )
                except MessagingProviderError as error:
                    _record_automation_failure(session_factory, claimed.id, error)
                else:
                    _record_automation_success(session_factory, claimed.id, result)
                _advance_outbox_candidate(session_factory, family, event_id)
                break
        elif family == "group":
            candidate_by_id = {
                candidate.event_id: candidate for candidate in candidates
            }
            for event_id in ordered_ids:
                automation_runtime.check_new_work_window(reserve_seconds=15)
                candidate = candidate_by_id.get(event_id)
                if candidate is None:
                    _advance_outbox_candidate(session_factory, family, event_id)
                    continue
                claimed = _claim_telegram_group_message(
                    session_factory, candidate, automation=True
                )
                if claimed is None:
                    _advance_outbox_candidate(session_factory, family, event_id)
                    continue
                attempted += 1
                _ensure_unsubmitted_claim_has_delivery_budget(
                    session_factory, claimed.event.id
                )
                try:
                    result = _run_provider(
                        provider.send_group_message(  # type: ignore[attr-defined]
                            claimed.request,
                            dispatch_context=claimed.dispatch_context,
                        )
                    )
                except MessagingProviderError as error:
                    _record_automation_failure(session_factory, claimed.event.id, error)
                else:
                    _record_automation_success(
                        session_factory, claimed.event.id, result
                    )
                _advance_outbox_candidate(session_factory, family, event_id)
                break
        elif family == "private":
            candidate_by_id = {
                candidate.event_id: candidate for candidate in candidates
            }
            for event_id in ordered_ids:
                automation_runtime.check_new_work_window(reserve_seconds=15)
                candidate = candidate_by_id.get(event_id)
                if candidate is None:
                    _advance_outbox_candidate(session_factory, family, event_id)
                    continue
                claimed = _claim_telegram_private_message(
                    session_factory, candidate, automation=True
                )
                if claimed is None:
                    _advance_outbox_candidate(session_factory, family, event_id)
                    continue
                attempted += 1
                _ensure_unsubmitted_claim_has_delivery_budget(
                    session_factory, claimed.event.id
                )
                try:
                    result = _run_provider(
                        provider.send_private_message(  # type: ignore[attr-defined]
                            claimed.request,
                            dispatch_context=claimed.dispatch_context,
                        )
                    )
                except MessagingProviderError as error:
                    _record_automation_failure(session_factory, claimed.event.id, error)
                else:
                    _record_automation_success(
                        session_factory, claimed.event.id, result
                    )
                _advance_outbox_candidate(session_factory, family, event_id)
                break
        elif family == "other":
            if ordered_ids:
                automation_runtime.check_new_work_window(reserve_seconds=15)
                attempted += _dispatch_one_other_outbox_event(
                    session_factory, provider, event_id=ordered_ids[0]
                )
                _advance_outbox_candidate(session_factory, family, ordered_ids[0])
    return attempted


def _automation_event_ids(
    session_factory: sessionmaker[Session], family: str, family_filter, limit: int
) -> list[UUID]:
    """Read one durable rotated page without checkpointing unexamined work."""
    with session_factory() as session:
        cursor = session.get(AutomationStageCursor, f"outbox:{family}")
        last_id = cursor.last_candidate_id if cursor else None
        base = select(MessageOutbox.id).where(
            family_filter,
            MessageOutbox.delivery_status == "pending",
            MessageOutbox.available_at <= func.clock_timestamp(),
        )
        statement = base.order_by(MessageOutbox.id)
        if last_id:
            statement = statement.where(MessageOutbox.id > UUID(last_id))
        ordered_ids = list(session.scalars(statement.limit(limit)).all())
        if last_id and len(ordered_ids) < limit:
            wrap = base.where(MessageOutbox.id <= UUID(last_id)).order_by(
                MessageOutbox.id
            )
            ordered_ids.extend(
                session.scalars(wrap.limit(limit - len(ordered_ids))).all()
            )
        session.rollback()
    return ordered_ids


def _advance_outbox_candidate(
    session_factory: sessionmaker[Session], family: str, event_id: UUID
) -> None:
    with session_factory() as session:
        advance_candidate_cursor(session, f"outbox:{family}", event_id)
        session.commit()


def _record_automation_success(session_factory, event_id, result) -> None:
    with automation_runtime.recording_known_outcome():
        _record_success(session_factory, event_id, result)


def _record_automation_failure(session_factory, event_id, error) -> None:
    with automation_runtime.recording_known_outcome():
        _record_failure(session_factory, event_id, error)


def _check_automation_claim_commit_budget(automation: bool) -> None:
    if automation:
        automation_runtime.check_new_work_window(reserve_seconds=15)


def _ensure_unsubmitted_claim_has_delivery_budget(session_factory, event_id) -> None:
    """Release a committed claim if bounded delivery cannot still start."""
    try:
        # Telegram may verify bot connectivity (one request), submit delivery
        # (one request), and persist the known outcome (one bounded DB write).
        automation_runtime.check_new_work_window(reserve_seconds=15)
    except automation_runtime.AutomationDeadlineReached:
        with automation_runtime.recording_known_outcome():
            with session_factory.begin() as session:
                session.execute(
                    update(MessageOutbox)
                    .where(
                        MessageOutbox.id == event_id,
                        MessageOutbox.delivery_status == "processing",
                        MessageOutbox.attempt_count > 0,
                    )
                    .values(
                        delivery_status="pending",
                        attempt_count=MessageOutbox.attempt_count - 1,
                        claimed_at=None,
                    )
                )
        raise


def _dispatch_one_other_outbox_event(
    session_factory: sessionmaker[Session],
    provider: MessagingProvider,
    *,
    event_id: UUID,
) -> int:
    """Claim and deliver at most one due non-specialized outbox event."""
    with session_factory() as session:
        automation_runtime.check_new_work_window(reserve_seconds=15)
        rows = claim_due_events(
            session,
            limit=1,
            exclude_event_types=(
                "challenge_published",
                "challenge_closed",
                *GROUP_MESSAGE_EVENT_TYPES,
                *PRIVATE_MESSAGE_EVENT_TYPES,
            ),
            candidate_ids=(event_id,),
        )
        if not rows:
            return 0
        row = rows[0]
        event = _ClaimedEvent(
            id=row.id,
            challenge_id=row.challenge_id,
            event_type=row.event_type,
            idempotency_key=row.idempotency_key,
            payload=dict(row.payload),
            poll_reference=None,
        )
        # Do not durably claim unless the bounded connectivity check, delivery,
        # and result-recording windows remain available after this transaction.
        automation_runtime.check_new_work_window(reserve_seconds=15)
        session.commit()
    _ensure_unsubmitted_claim_has_delivery_budget(session_factory, event.id)
    try:
        operation, request = _prepare_delivery(event)
        result = _deliver(provider, operation, request)
    except (ValidationError, ValueError):
        _record_automation_failure(
            session_factory,
            event.id,
            MessagingProviderError(MessagingErrorCode.INVALID_OUTBOX_PAYLOAD),
        )
    except MessagingProviderError as error:
        _record_automation_failure(session_factory, event.id, error)
    else:
        _record_automation_success(session_factory, event.id, result)
    return 1


def _group_message_candidates(
    session_factory: sessionmaker[Session],
    *,
    limit: int | None = None,
    candidate_ids: tuple[UUID, ...] | None = None,
) -> list[_GroupMessageCandidate]:
    """Read all due group intents in stable order so blocked rows cannot starve."""
    if candidate_ids == ():
        return []
    candidates: list[_GroupMessageCandidate] = []
    after: tuple[datetime, UUID] | None = None
    page_size = 128
    examined = 0
    with session_factory() as session:
        while True:
            statement = (
                select(
                    MessageOutbox.id,
                    MessageOutbox.challenge_id,
                    Challenge.learning_group_id,
                    MessageOutbox.created_at,
                )
                .join(Challenge, Challenge.id == MessageOutbox.challenge_id)
                .where(
                    MessageOutbox.event_type.in_(GROUP_MESSAGE_EVENT_TYPES),
                    MessageOutbox.delivery_status == "pending",
                    MessageOutbox.available_at <= func.clock_timestamp(),
                    *(
                        (MessageOutbox.id.in_(candidate_ids),)
                        if candidate_ids is not None
                        else ()
                    ),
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
            examined += len(rows)
            candidates.extend(
                _GroupMessageCandidate(event_id, challenge_id, group_id)
                for event_id, challenge_id, group_id, _created_at in rows
            )
            if limit is not None and examined >= limit:
                candidates = candidates[:limit]
                break
            last_row = rows[-1]
            after = (last_row.created_at, last_row.id)
            if len(rows) < page_size:
                break
    return candidates


def _private_message_candidates(
    session_factory: sessionmaker[Session],
    *,
    limit: int | None = None,
    candidate_ids: tuple[UUID, ...] | None = None,
) -> list[_PrivateMessageCandidate]:
    """Scan all due private events so blocked recipients cannot starve others."""
    if candidate_ids == ():
        return []
    with session_factory() as session:
        rows = session.execute(
            select(
                MessageOutbox.id, MessageOutbox.challenge_id, MessageOutbox.student_id
            )
            .where(
                MessageOutbox.event_type.in_(PRIVATE_MESSAGE_EVENT_TYPES),
                MessageOutbox.delivery_status == "pending",
                MessageOutbox.available_at <= func.clock_timestamp(),
                MessageOutbox.student_id.is_not(None),
                *(
                    (MessageOutbox.id.in_(candidate_ids),)
                    if candidate_ids is not None
                    else ()
                ),
            )
            .order_by(MessageOutbox.created_at, MessageOutbox.id)
            .limit(limit)
        ).all()
    return [
        _PrivateMessageCandidate(event_id, challenge_id, student_id)
        for event_id, challenge_id, student_id in rows
        if student_id is not None
    ]


def _claim_telegram_private_message(
    session_factory: sessionmaker[Session],
    candidate: _PrivateMessageCandidate,
    *,
    automation: bool = False,
) -> _ClaimedTelegramPrivateMessage | None:
    """Pin a currently active original identity and commit claim before provider I/O."""
    with session_factory() as session:
        student = session.scalar(
            select(Student)
            .where(Student.id == candidate.student_id)
            .with_for_update(skip_locked=True)
        )
        event_hint = session.execute(
            select(
                MessageOutbox.payload, MessageOutbox.provider_poll_association_id
            ).where(
                MessageOutbox.id == candidate.event_id,
                MessageOutbox.challenge_id == candidate.challenge_id,
                MessageOutbox.student_id == candidate.student_id,
                MessageOutbox.event_type.in_(PRIVATE_MESSAGE_EVENT_TYPES),
                MessageOutbox.delivery_status == "pending",
                MessageOutbox.available_at <= func.clock_timestamp(),
            )
        ).one_or_none()
        if student is None or event_hint is None:
            session.rollback()
            return None
        payload_hint = event_hint.payload
        identity_id = (
            payload_hint.get("identity_id") if isinstance(payload_hint, dict) else None
        )
        if not isinstance(identity_id, str):
            _fail_private_payload(session, candidate.event_id)
            return None
        try:
            identity_uuid = UUID(identity_id)
        except ValueError:
            _fail_private_payload(session, candidate.event_id)
            return None
        identity = session.scalar(
            select(StudentExternalIdentity)
            .where(
                StudentExternalIdentity.id == identity_uuid,
                StudentExternalIdentity.student_id == student.id,
            )
            .with_for_update(skip_locked=True)
        )
        if identity is None:
            session.rollback()
            return None
        if identity.status != "active" or identity.revoked_at is not None:
            session.rollback()
            return None
        association = session.scalar(
            select(ProviderPollAssociation).where(
                ProviderPollAssociation.id == event_hint.provider_poll_association_id,
                ProviderPollAssociation.challenge_id == candidate.challenge_id,
            )
        )
        challenge = session.scalar(
            select(Challenge).where(Challenge.id == candidate.challenge_id)
        )
        event = session.scalar(
            select(MessageOutbox)
            .where(
                MessageOutbox.id == candidate.event_id,
                MessageOutbox.challenge_id == candidate.challenge_id,
                MessageOutbox.student_id == candidate.student_id,
                MessageOutbox.event_type.in_(PRIVATE_MESSAGE_EVENT_TYPES),
                MessageOutbox.delivery_status == "pending",
                MessageOutbox.available_at <= func.clock_timestamp(),
            )
            .with_for_update(skip_locked=True)
        )
        if event is None or challenge is None or association is None:
            session.rollback()
            return None
        claim_now = session.scalar(select(func.clock_timestamp()))
        try:
            payload = event.payload
            expected_keys = {
                "challenge_id",
                "student_id",
                "history_id",
                "identity_id",
                "provider_poll_association_id",
                "text",
                "idempotency_key",
            }
            if set(payload) != expected_keys:
                raise ValueError
            if (
                payload["challenge_id"] != str(challenge.id)
                or payload["student_id"] != str(student.id)
                or payload["identity_id"] != str(identity.id)
                or payload["provider_poll_association_id"] != str(association.id)
                or event.provider_poll_association_id != association.id
                or event.idempotency_key != payload["idempotency_key"]
                or event.idempotency_key
                != f"{event.event_type.replace('_', '-')}:{challenge.id}:{student.id}"
                or association.provider != "telegram"
                or identity.provider != association.provider
                or identity.provider_account_id != association.provider_account_id
            ):
                raise ValueError
            if not challenge.published_at or not challenge.eligible_participant_count:
                raise ValueError
            publication = session.get(MessageOutbox, association.publication_outbox_id)
            if (
                publication is None
                or publication.challenge_id != challenge.id
                or publication.event_type != "challenge_published"
                or publication.delivery_status != "sent"
                or not publication.provider_reference
            ):
                raise ValueError
            published_request = PublishPollRequest.model_validate(publication.payload)
            reference = validate_poll_reference(
                publication.provider_reference, challenge.id
            )
            if (
                published_request.challenge_id != challenge.id
                or published_request.learning_group_id != challenge.learning_group_id
                or published_request.question_id != challenge.question_id
                or reference.bot_id != int(association.provider_account_id)
                or reference.poll_id != association.provider_poll_id
                or str(reference.chat_id) != association.provider_chat_id
                or str(reference.message_id) != association.provider_message_id
            ):
                raise ValueError
            history_id = UUID(payload["history_id"])
            history = session.scalar(
                select(ChallengeResponseHistory).where(
                    ChallengeResponseHistory.id == history_id,
                    ChallengeResponseHistory.challenge_id == challenge.id,
                    ChallengeResponseHistory.student_id == student.id,
                    ChallengeResponseHistory.external_identity_id == identity.id,
                    ChallengeResponseHistory.provider_poll_association_id
                    == association.id,
                    ChallengeResponseHistory.action == "answered",
                )
            )
            if history is None:
                raise ValueError
            inbound = session.get(MessagingInboundUpdate, history.inbound_update_id)
            if (
                identity.verified_at >= history.received_at
                or inbound is None
                or inbound.provider != identity.provider
                or inbound.provider_account_id != identity.provider_account_id
                or inbound.provider_poll_association_id != association.id
                or inbound.event_kind != "poll_answer"
                or inbound.status != "processed"
                or inbound.last_error_code
                not in {"poll_response_accepted", "poll_response_stale"}
                or inbound.received_at != history.received_at
                or inbound.sequence_epoch != history.sequence_epoch
                or inbound.provider_sequence != history.provider_sequence
            ):
                raise ValueError
            if event.event_type == "private_incorrect_explanation":
                finalization = session.scalar(
                    select(ChallengeResponseFinalization).where(
                        ChallengeResponseFinalization.id == event.finalization_id,
                        ChallengeResponseFinalization.challenge_id == challenge.id,
                        ChallengeResponseFinalization.student_id == student.id,
                        ChallengeResponseFinalization.lifecycle_policy_version
                        == "participation-v1",
                        ChallengeResponseFinalization.outcome == "answered",
                        ChallengeResponseFinalization.final_response_history_id
                        == history.id,
                    )
                )
                question = session.scalar(
                    select(Question).where(
                        Question.id == challenge.question_id,
                        Question.status.in_(("published", "archived")),
                    )
                )
                explanation = (
                    _normalize_published_explanation(question.explanation)
                    if question is not None
                    else None
                )
                incorrect = (
                    session.scalar(
                        select(QuestionOption.is_correct).where(
                            QuestionOption.id == history.selected_question_option_id,
                            QuestionOption.question_id == challenge.question_id,
                        )
                    )
                    is False
                )
                answered = session.scalar(
                    select(
                        func.count(
                            func.distinct(ChallengeResponseFinalization.student_id)
                        )
                    )
                    .join(
                        ChallengeParticipant,
                        and_(
                            ChallengeParticipant.challenge_id
                            == ChallengeResponseFinalization.challenge_id,
                            ChallengeParticipant.student_id
                            == ChallengeResponseFinalization.student_id,
                        ),
                    )
                    .where(
                        ChallengeResponseFinalization.challenge_id == challenge.id,
                        ChallengeResponseFinalization.lifecycle_policy_version
                        == "participation-v1",
                        ChallengeResponseFinalization.outcome == "answered",
                    )
                )
                delay_elapsed = (
                    finalization is not None
                    and finalization.first_valid_received_at is not None
                    and challenge.private_explanation_delay_minutes is not None
                    and claim_now
                    >= finalization.first_valid_received_at
                    + timedelta(
                        minutes=challenge.private_explanation_delay_minutes or 0
                    )
                )
                if (
                    challenge.lifecycle_policy_version != "participation-v1"
                    or finalization is None
                    or not incorrect
                    or explanation is None
                    or payload["text"] != explanation
                    or not (
                        delay_elapsed
                        or answered == challenge.eligible_participant_count
                    )
                ):
                    raise ValueError
            else:
                finalization = session.get(
                    ChallengeResponseFinalization, event.finalization_id
                )
                if (
                    challenge.lifecycle_policy_version != "participation-v1"
                    or finalization is None
                    or finalization.challenge_id != challenge.id
                    or finalization.student_id != student.id
                    or finalization.lifecycle_policy_version != "participation-v1"
                    or finalization.outcome != "answered"
                    or finalization.final_response_history_id != history.id
                ):
                    raise ValueError
                ledger = session.scalar(
                    select(PointTransaction)
                    .join(
                        ChallengeScoreSettlement,
                        ChallengeScoreSettlement.id == PointTransaction.settlement_id,
                    )
                    .where(
                        PointTransaction.challenge_id == challenge.id,
                        PointTransaction.student_id == student.id,
                        PointTransaction.final_response_history_id == history.id,
                        PointTransaction.outcome == "correct",
                        PointTransaction.points > 0,
                        ChallengeScoreSettlement.challenge_id == challenge.id,
                    )
                )
                if ledger is None:
                    raise ValueError
                badge_names = session.scalars(
                    select(StudentBadge.badge_code)
                    .where(
                        StudentBadge.triggering_settlement_id == ledger.settlement_id,
                        StudentBadge.student_id == student.id,
                    )
                    .order_by(StudentBadge.badge_code.asc())
                ).all()
                readable = {
                    "daily_star": "Daily Star",
                    "maths_explorer": "Maths Explorer",
                }
                expected_text = f"Congratulations! You earned {ledger.points} points."
                earned = [readable[name] for name in badge_names if name in readable]
                if earned:
                    expected_text += " You also earned: " + ", ".join(earned) + "."
                if payload["text"] != expected_text:
                    raise ValueError
            request = PrivateMessageRequest(
                challenge_id=challenge.id,
                student_id=student.id,
                text=payload["text"],
                idempotency_key=event.idempotency_key,
            )
        except (
            MessagingProviderError,
            ValidationError,
            TypeError,
            ValueError,
            KeyError,
        ):
            _fail_claim(event, MessagingErrorCode.INVALID_OUTBOX_PAYLOAD)
            session.commit()
            return None
        dispatch_context = PrivateMessageDispatchContext(
            provider=identity.provider,
            provider_account_id=identity.provider_account_id,
            recipient_id=identity.provider_user_id,
        )
        event.delivery_status = "processing"
        event.attempt_count += 1
        event.claimed_at = claim_now
        event.sent_at = None
        _check_automation_claim_commit_budget(automation)
        session.commit()
        return _ClaimedTelegramPrivateMessage(
            _ClaimedEvent(
                id=event.id,
                challenge_id=event.challenge_id,
                event_type=event.event_type,
                idempotency_key=event.idempotency_key,
                payload=dict(event.payload),
                poll_reference=None,
            ),
            request,
            dispatch_context,
        )


def _fail_private_payload(session: Session, event_id: UUID) -> None:
    event = session.scalar(
        select(MessageOutbox)
        .where(
            MessageOutbox.id == event_id,
            MessageOutbox.delivery_status == "pending",
        )
        .with_for_update(skip_locked=True)
    )
    if event is not None:
        _fail_claim(event, MessagingErrorCode.INVALID_OUTBOX_PAYLOAD)
        session.commit()


def _claim_telegram_group_message(
    session_factory: sessionmaker[Session],
    candidate: _GroupMessageCandidate,
    *,
    automation: bool = False,
) -> _ClaimedTelegramGroupMessage | None:
    """Revalidate intent, lifecycle and original destination before claim commit."""
    with session_factory() as session:
        group = group_repository.get_group(
            session, candidate.learning_group_id, for_update=True
        )
        mapping = telegram_group_repository.get_mapping(
            session, candidate.learning_group_id, for_update=True
        )
        challenge = session.scalar(
            select(Challenge)
            .where(Challenge.id == candidate.challenge_id)
            .with_for_update(skip_locked=True)
        )
        event = session.scalar(
            select(MessageOutbox)
            .where(
                MessageOutbox.id == candidate.event_id,
                MessageOutbox.challenge_id == candidate.challenge_id,
                MessageOutbox.event_type.in_(GROUP_MESSAGE_EVENT_TYPES),
                MessageOutbox.delivery_status == "pending",
                MessageOutbox.available_at <= func.clock_timestamp(),
            )
            .with_for_update(skip_locked=True)
        )
        if event is None or challenge is None or group is None:
            session.rollback()
            return None
        # Account for time spent waiting on the group, mapping, challenge, and
        # outbox locks before evaluating the frozen lifecycle deadline.
        now = datetime.now(UTC)
        if (
            group.status != "active"
            or mapping is None
            or mapping.registration_status != "active"
            or challenge.learning_group_id != group.id
        ):
            session.rollback()
            return None

        # Only an original, successfully delivered poll can authorize a message.
        association = session.scalar(
            select(ProviderPollAssociation)
            .join(
                MessageOutbox,
                MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
            )
            .where(
                ProviderPollAssociation.challenge_id == challenge.id,
                MessageOutbox.event_type == "challenge_published",
                MessageOutbox.delivery_status == "sent",
                MessageOutbox.provider_reference.is_not(None),
            )
        )
        if association is None:
            session.rollback()
            return None
        publication = session.get(MessageOutbox, association.publication_outbox_id)
        try:
            if publication is None or publication.event_type != "challenge_published":
                raise MessagingProviderError(MessagingErrorCode.UNKNOWN_POLL_REFERENCE)
            published_request = PublishPollRequest.model_validate(publication.payload)
            if (
                published_request.challenge_id != challenge.id
                or published_request.learning_group_id != group.id
                or published_request.question_id != challenge.question_id
            ):
                raise MessagingProviderError(MessagingErrorCode.UNKNOWN_POLL_REFERENCE)
            reference = validate_poll_reference(
                publication.provider_reference, challenge.id
            )
        except (MessagingProviderError, ValidationError, TypeError, ValueError):
            session.rollback()
            return None
        if (
            association.provider != "telegram"
            or str(reference.bot_id) != association.provider_account_id
            or str(reference.chat_id) != association.provider_chat_id
            or str(reference.message_id) != association.provider_message_id
            or reference.poll_id != association.provider_poll_id
            or mapping.telegram_chat_id != reference.chat_id
        ):
            session.rollback()
            return None

        try:
            payload = event.payload
            expected_keys = (
                {"challenge_id", "learning_group_id", "text", "idempotency_key"}
                if event.event_type == "participation_threshold_reached"
                else {
                    "challenge_id",
                    "learning_group_id",
                    "question_id",
                    "provider_poll_association_id",
                    "text",
                    "idempotency_key",
                }
            )
            if set(payload) != expected_keys:
                raise ValueError
            request = GroupMessageRequest.model_validate(
                {
                    key: payload[key]
                    for key in (
                        "challenge_id",
                        "learning_group_id",
                        "text",
                        "idempotency_key",
                    )
                }
            )
            valid = (
                request.challenge_id == challenge.id
                and request.learning_group_id == group.id
                and request.idempotency_key == event.idempotency_key
                and event.idempotency_key
                == f"{event.event_type.replace('_', '-')}:{challenge.id}"
            )
            if event.event_type == "participation_threshold_reached":
                answered = session.scalar(
                    select(
                        func.count(
                            func.distinct(ChallengeResponseFinalization.student_id)
                        )
                    )
                    .join(
                        ChallengeParticipant,
                        and_(
                            ChallengeParticipant.challenge_id
                            == ChallengeResponseFinalization.challenge_id,
                            ChallengeParticipant.student_id
                            == ChallengeResponseFinalization.student_id,
                        ),
                    )
                    .where(
                        ChallengeResponseFinalization.challenge_id == challenge.id,
                        ChallengeResponseFinalization.lifecycle_policy_version
                        == "participation-v1",
                        ChallengeResponseFinalization.outcome == "answered",
                    )
                )
                valid = (
                    valid
                    and event.provider_poll_association_id is None
                    and request.text == PARTICIPATION_ENCOURAGEMENT_TEXT
                )
                valid = valid and _participation_encouragement_is_due(
                    challenge, finalized_answered_count=answered or 0, now=now
                )
            else:
                evidence_exists = session.scalar(
                    select(ProviderPollClosureEvidence.id).where(
                        ProviderPollClosureEvidence.challenge_id == challenge.id,
                        ProviderPollClosureEvidence.provider_poll_association_id
                        == association.id,
                    )
                )
                finalized_count = session.scalar(
                    select(
                        func.count(
                            func.distinct(ChallengeResponseFinalization.student_id)
                        )
                    )
                    .join(
                        ChallengeParticipant,
                        and_(
                            ChallengeParticipant.challenge_id
                            == ChallengeResponseFinalization.challenge_id,
                            ChallengeParticipant.student_id
                            == ChallengeResponseFinalization.student_id,
                        ),
                    )
                    .where(
                        ChallengeResponseFinalization.challenge_id == challenge.id,
                        ChallengeResponseFinalization.lifecycle_policy_version
                        == "participation-v1",
                    )
                )
                question = session.scalar(
                    select(Question).where(
                        Question.id == challenge.question_id,
                        Question.status.in_(("published", "archived")),
                    )
                )
                explanation = (
                    _normalize_published_explanation(question.explanation)
                    if question is not None
                    else None
                )
                valid = (
                    valid
                    and challenge.lifecycle_policy_version == "participation-v1"
                    and challenge.status == "closed"
                    and challenge.closed_at is not None
                    and challenge.eligible_participant_count is not None
                    and finalized_count == challenge.eligible_participant_count
                    and evidence_exists is not None
                    and payload.get("question_id") == str(challenge.question_id)
                    and payload.get("provider_poll_association_id")
                    == str(association.id)
                    and event.provider_poll_association_id == association.id
                    and explanation is not None
                    and request.text == explanation
                )
        except (ValidationError, TypeError, ValueError):
            # Malformed immutable intents are terminal and must not be sent.
            event.delivery_status = "failed"
            event.attempt_count += 1
            event.claimed_at = None
            event.last_error = MessagingErrorCode.INVALID_OUTBOX_PAYLOAD.value
            session.commit()
            return None
        if not valid:
            session.rollback()
            return None

        event.delivery_status = "processing"
        event.attempt_count += 1
        event.claimed_at = now
        event.sent_at = None
        _check_automation_claim_commit_budget(automation)
        session.commit()
        return _ClaimedTelegramGroupMessage(
            _ClaimedEvent(
                event.id,
                event.challenge_id,
                event.event_type,
                event.idempotency_key,
                dict(event.payload),
                publication.provider_reference,
            ),
            request,
            TelegramDispatchContext(
                challenge_id=challenge.id,
                learning_group_id=group.id,
                chat_id=reference.chat_id,
                bot_id=reference.bot_id,
            ),
        )


def _publication_candidates(
    session_factory: sessionmaker[Session],
    *,
    limit: int,
    candidate_ids: tuple[UUID, ...] | None = None,
) -> list[_PublicationCandidate]:
    if candidate_ids == ():
        return []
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
                *(
                    (MessageOutbox.id.in_(candidate_ids),)
                    if candidate_ids is not None
                    else ()
                ),
            )
            .order_by(MessageOutbox.created_at, MessageOutbox.id)
            .limit(limit)
        ).all()
    return [_PublicationCandidate(*row) for row in rows]


def _closure_candidates(
    session_factory: sessionmaker[Session],
    *,
    limit: int,
    candidate_ids: tuple[UUID, ...] | None = None,
) -> list[tuple[UUID, UUID]]:
    """Find the first valid, ready closures without letting blocked rows starve.

    Read pages in deterministic outbox order and validate references before
    returning candidates. Only the later claim transaction can move a row to
    processing; this read-only scan may continue past invalid references.
    """
    if candidate_ids == ():
        return []
    publication = MessageOutbox.__table__.alias("sent_publication")
    candidates: list[tuple[UUID, UUID]] = []
    after: tuple[datetime, UUID] | None = None
    page_size = min(max(limit * 2, 32), 128)
    with session_factory() as session:
        examined = 0
        scan_limit = len(candidate_ids) if candidate_ids is not None else None
        while len(candidates) < limit and (scan_limit is None or examined < scan_limit):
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
                    *(
                        (MessageOutbox.id.in_(candidate_ids),)
                        if candidate_ids is not None
                        else ()
                    ),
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
                examined += 1
                try:
                    validate_poll_reference(reference, challenge_id)
                except MessagingProviderError:
                    continue
                candidates.append((event_id, challenge_id))
                if len(candidates) >= limit or (
                    scan_limit is not None and examined >= scan_limit
                ):
                    break
            last_row = rows[-1]
            after = (last_row.created_at, last_row.id)
            if len(rows) < page_size:
                break
    return candidates


def _claim_telegram_closure(
    session_factory: sessionmaker[Session],
    event_id: UUID,
    challenge_id: UUID,
    *,
    automation: bool = False,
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
        _check_automation_claim_commit_budget(automation)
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
    session_factory: sessionmaker[Session],
    candidate: _PublicationCandidate,
    *,
    automation: bool = False,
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
        _check_automation_claim_commit_budget(automation)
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
    elif isinstance(result, MessageResult):
        event.provider_reference = result.message_reference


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
    with session_factory() as session:
        identity = session.execute(
            select(MessageOutbox.event_type, MessageOutbox.challenge_id).where(
                MessageOutbox.id == event_id
            )
        ).one_or_none()
        if identity is not None and identity.event_type in PRIVATE_MESSAGE_EVENT_TYPES:
            session.rollback()
            with session_factory.begin() as private_session:
                event = private_session.scalar(
                    select(MessageOutbox)
                    .where(
                        MessageOutbox.id == event_id,
                        MessageOutbox.event_type.in_(PRIVATE_MESSAGE_EVENT_TYPES),
                        MessageOutbox.delivery_status == "processing",
                    )
                    .with_for_update()
                )
                if event is None:
                    return
                _record_private_message_failure(event, error)
            return
        if identity is not None and identity.event_type in GROUP_MESSAGE_EVENT_TYPES:
            challenge_id = identity.challenge_id
            learning_group_id = session.scalar(
                select(Challenge.learning_group_id).where(Challenge.id == challenge_id)
            )
            if learning_group_id is None:
                session.rollback()
                return
            # Closure takes group -> challenge -> outbox locks. Retry decisions
            # use group -> mapping -> challenge -> outbox, so closure cannot
            # race a pending retry back into the queue.
            group = group_repository.get_group(
                session, learning_group_id, for_update=True
            )
            if group is None:
                session.rollback()
                return
            telegram_group_repository.get_mapping(
                session, learning_group_id, for_update=True
            )
            challenge = session.scalar(
                select(Challenge).where(Challenge.id == challenge_id).with_for_update()
            )
            event = session.scalar(
                select(MessageOutbox)
                .where(
                    MessageOutbox.id == event_id,
                    MessageOutbox.delivery_status == "processing",
                )
                .with_for_update()
            )
            if event is None:
                session.rollback()
                return
            _record_group_message_failure_in_session(session, event, challenge, error)
            session.commit()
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
        retryable = error.retryable
        event.last_error = error.code.value
        event.delivery_status = "pending" if retryable else "failed"
        event.claimed_at = None
        event.sent_at = None
        if retryable:
            delay = (
                error.retry_after_seconds
                if error.retry_after_seconds is not None
                else DEFAULT_RETRY_DELAY_SECONDS
            )
            event.available_at = datetime.now(UTC) + timedelta(seconds=delay)


def _record_group_message_failure_in_session(
    session: Session,
    event: MessageOutbox,
    challenge: Challenge | None,
    error: MessagingProviderError,
) -> None:
    """Record bounded group retry under the lifecycle closure lock order."""
    retryable = error.retryable
    event.last_error = error.code.value
    now = datetime.now(UTC)
    if retryable and event.event_type == "participation_threshold_reached":
        answered = session.scalar(
            select(func.count(func.distinct(ChallengeResponseFinalization.student_id)))
            .join(
                ChallengeParticipant,
                and_(
                    ChallengeParticipant.challenge_id
                    == ChallengeResponseFinalization.challenge_id,
                    ChallengeParticipant.student_id
                    == ChallengeResponseFinalization.student_id,
                ),
            )
            .where(
                ChallengeResponseFinalization.challenge_id == event.challenge_id,
                ChallengeResponseFinalization.lifecycle_policy_version
                == "participation-v1",
                ChallengeResponseFinalization.outcome == "answered",
            )
        )
        if challenge is None or challenge.status != "published":
            retryable = False
            event.last_error = "suppressed_after_challenge_close"
        elif (
            challenge.early_completion_required_count is not None
            and (answered or 0) >= challenge.early_completion_required_count
        ):
            retryable = False
            event.last_error = "suppressed_after_early_completion"
        elif not _participation_encouragement_is_due(
            challenge,
            finalized_answered_count=answered or 0,
            now=now,
        ):
            retryable = False
            event.last_error = "suppressed_after_challenge_close"

    if retryable and event.attempt_count >= GROUP_MESSAGE_MAX_ATTEMPTS:
        retryable = False
    if retryable:
        delay = GROUP_MESSAGE_RETRY_DELAYS_SECONDS[
            min(
                event.attempt_count - 1,
                len(GROUP_MESSAGE_RETRY_DELAYS_SECONDS) - 1,
            )
        ]
        if error.retry_after_seconds is not None:
            delay = max(delay, error.retry_after_seconds)
        event.delivery_status = "pending"
        event.available_at = now + timedelta(seconds=delay)
    else:
        event.delivery_status = "failed"
    event.claimed_at = None
    event.sent_at = None


def _record_private_message_failure(
    event: MessageOutbox, error: MessagingProviderError
) -> None:
    """Apply bounded retry only to provider-confirmed retryable private failures."""
    event.last_error = error.code.value
    event.claimed_at = None
    event.sent_at = None
    if not error.retryable or event.attempt_count >= GROUP_MESSAGE_MAX_ATTEMPTS:
        event.delivery_status = "failed"
        return
    delay = GROUP_MESSAGE_RETRY_DELAYS_SECONDS[
        min(event.attempt_count - 1, len(GROUP_MESSAGE_RETRY_DELAYS_SECONDS) - 1)
    ]
    if error.retry_after_seconds is not None:
        delay = max(delay, error.retry_after_seconds)
    event.delivery_status = "pending"
    event.available_at = datetime.now(UTC) + timedelta(seconds=delay)
