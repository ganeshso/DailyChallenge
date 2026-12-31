"""Transactional persistence and explicit claims for inbound provider updates."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import case, func, or_, select, text
from sqlalchemy import update as sql_update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.messaging.models import MessagingInboundUpdate
from app.modules.messaging.telegram_webhook import NormalizedInboundUpdate

PROVIDER_TELEGRAM = "telegram"
SEQUENCE_BOUNDARY_AMBIGUOUS = "sequence_boundary_ambiguous"
SEQUENCE_BOUNDARY_UNRESOLVED = "sequence_boundary_unresolved"
DOWNSTREAM_NOT_IMPLEMENTED = "downstream_not_implemented"
LINK_ATTEMPT_LIMIT = 5
LINK_ATTEMPT_WINDOW_SECONDS = 15 * 60
SEQUENCE_GAP_SECONDS = 7 * 24 * 60 * 60


@dataclass(frozen=True)
class ReceiptResult:
    """Durable receipt outcome returned without exposing event details."""

    accepted: bool
    duplicate: bool = False
    rate_limited: bool = False
    retry_after_seconds: int = 0


@dataclass(frozen=True)
class InboundClaim:
    """Private one-shot claim handle; claim tokens are never logged or returned."""

    update_id: UUID
    claim_token: UUID


def acquire_provider_sequence_lock(
    session: Session, *, provider: str, provider_account_id: str
) -> None:
    """Serialize receipt and response processing for one provider account."""
    lock_key = f"{provider}:{provider_account_id}"
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": lock_key},
    )


def persist_inbound_update(
    session: Session,
    settings: Settings,
    update: NormalizedInboundUpdate,
) -> ReceiptResult:
    """Persist one normalized update under a per-account transaction lock."""
    if settings.telegram_webhook_bot_id is None:
        raise ValueError("webhook_configuration_missing")
    account_id = str(settings.telegram_webhook_bot_id)
    acquire_provider_sequence_lock(
        session, provider=PROVIDER_TELEGRAM, provider_account_id=account_id
    )

    existing_id = session.scalar(
        select(MessagingInboundUpdate.id).where(
            MessagingInboundUpdate.provider == PROVIDER_TELEGRAM,
            MessagingInboundUpdate.provider_account_id == account_id,
            MessagingInboundUpdate.provider_update_id == update.provider_update_id,
        )
    )
    if existing_id is not None:
        return ReceiptResult(accepted=True, duplicate=True)

    if update.event_kind == "private_identity_start":
        window_now = session.scalar(select(func.clock_timestamp()))
        window_start = window_now - timedelta(seconds=LINK_ATTEMPT_WINDOW_SECONDS)
        session.execute(
            sql_update(MessagingInboundUpdate)
            .where(
                MessagingInboundUpdate.provider == PROVIDER_TELEGRAM,
                MessagingInboundUpdate.provider_account_id == account_id,
                MessagingInboundUpdate.rate_limit_subject_digest.is_not(None),
                MessagingInboundUpdate.received_at < window_start,
            )
            .values(rate_limit_subject_digest=None)
        )
        attempts = session.scalar(
            select(func.count())
            .select_from(MessagingInboundUpdate)
            .where(
                MessagingInboundUpdate.provider == PROVIDER_TELEGRAM,
                MessagingInboundUpdate.provider_account_id == account_id,
                MessagingInboundUpdate.event_kind == "private_identity_start",
                MessagingInboundUpdate.rate_limit_subject_digest
                == update.rate_limit_subject_digest,
                MessagingInboundUpdate.received_at >= window_start,
            )
        )
        if attempts >= LINK_ATTEMPT_LIMIT:
            return ReceiptResult(
                accepted=False,
                rate_limited=True,
                retry_after_seconds=LINK_ATTEMPT_WINDOW_SECONDS,
            )

    boundary_exists = (
        session.scalar(
            select(MessagingInboundUpdate.id)
            .where(
                MessagingInboundUpdate.provider == PROVIDER_TELEGRAM,
                MessagingInboundUpdate.provider_account_id == account_id,
                MessagingInboundUpdate.last_error_code == SEQUENCE_BOUNDARY_AMBIGUOUS,
            )
            .limit(1)
        )
        is not None
    )
    latest_receipt = session.scalar(
        select(func.max(MessagingInboundUpdate.received_at)).where(
            MessagingInboundUpdate.provider == PROVIDER_TELEGRAM,
            MessagingInboundUpdate.provider_account_id == account_id,
        )
    )
    status = "pending"
    error_code = None
    if update.event_kind == "poll_answer":
        if boundary_exists:
            status = "quarantined"
            error_code = SEQUENCE_BOUNDARY_UNRESOLVED

    # Sample the immutable receipt time after all lock waits and immediately
    # before INSERT. A delayed poll answer across Telegram's reset window is
    # quarantined from this database wall-clock sample. Private starts remain
    # processable, but add the sticky marker so later poll answers are held.
    received_at = session.scalar(select(func.clock_timestamp()))
    if (
        not boundary_exists
        and latest_receipt is not None
        and (received_at - latest_receipt).total_seconds() >= SEQUENCE_GAP_SECONDS
    ):
        if update.event_kind == "poll_answer":
            status = "quarantined"
            error_code = SEQUENCE_BOUNDARY_AMBIGUOUS
        else:
            error_code = SEQUENCE_BOUNDARY_AMBIGUOUS

    insert_result = session.execute(
        pg_insert(MessagingInboundUpdate)
        .values(
            provider=PROVIDER_TELEGRAM,
            provider_account_id=account_id,
            provider_update_id=update.provider_update_id,
            provider_sequence=update.provider_sequence,
            sequence_epoch=0,
            event_kind=update.event_kind,
            normalized_payload=update.normalized_payload,
            rate_limit_subject_digest=update.rate_limit_subject_digest,
            status=status,
            attempt_count=0,
            received_at=received_at,
            available_at=received_at,
            last_error_code=error_code,
            processed_at=received_at if status == "quarantined" else None,
        )
        .on_conflict_do_nothing(
            index_elements=["provider", "provider_account_id", "provider_update_id"]
        )
        .returning(MessagingInboundUpdate.id)
    )
    inserted_id = insert_result.scalar_one_or_none()
    if inserted_id is None:
        return ReceiptResult(accepted=True, duplicate=True)
    return ReceiptResult(accepted=True)


def claim_due_inbound_updates(
    session_factory: sessionmaker[Session],
    *,
    provider_account_id: str,
    limit: int,
    lease_seconds: int,
    event_kind: str | None = None,
    candidate_ids: Sequence[UUID] | None = None,
) -> list[InboundClaim]:
    """Claim due rows for one provider account and commit ownership tokens."""
    if not 1 <= limit <= 500 or not 30 <= lease_seconds <= 3600:
        raise ValueError("invalid_claim_limits")
    claims: list[InboundClaim] = []
    with session_factory() as session:
        now = session.scalar(select(func.clock_timestamp()))
        statement = (
            select(MessagingInboundUpdate)
            .where(
                or_(
                    (
                        (MessagingInboundUpdate.status == "pending")
                        & (MessagingInboundUpdate.available_at <= now)
                    ),
                    (
                        (MessagingInboundUpdate.status == "processing")
                        & (MessagingInboundUpdate.lease_expires_at <= now)
                    ),
                    (
                        (MessagingInboundUpdate.status == "quarantined")
                        & (
                            MessagingInboundUpdate.last_error_code
                            == "poll_response_stale_evidence_preserved"
                        )
                    ),
                )
                & (MessagingInboundUpdate.provider == PROVIDER_TELEGRAM)
                & (MessagingInboundUpdate.provider_account_id == provider_account_id)
            )
            .order_by(
                MessagingInboundUpdate.available_at, MessagingInboundUpdate.received_at
            )
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        if event_kind is not None:
            statement = statement.where(MessagingInboundUpdate.event_kind == event_kind)
        if candidate_ids is not None:
            statement = (
                statement.order_by(None)
                .where(MessagingInboundUpdate.id.in_(candidate_ids))
                .order_by(MessagingInboundUpdate.id)
            )
        rows = session.scalars(statement).all()
        for row in rows:
            token = uuid4()
            row.status = "processing"
            row.attempt_count += 1
            row.claimed_at = now
            row.lease_expires_at = now + timedelta(seconds=lease_seconds)
            row.processed_at = None
            row.claim_token = token
            claims.append(InboundClaim(row.id, token))
        session.commit()
    return claims


def annotate_unhandled_claim(
    session_factory: sessionmaker[Session], claim: InboundClaim
) -> bool:
    """Record a safe handoff without completing work owned by a later story."""
    with session_factory() as session:
        result = session.execute(
            sql_update(MessagingInboundUpdate)
            .where(
                MessagingInboundUpdate.id == claim.update_id,
                MessagingInboundUpdate.status == "processing",
                MessagingInboundUpdate.claim_token == claim.claim_token,
            )
            .values(
                last_error_code=case(
                    (
                        MessagingInboundUpdate.last_error_code.is_(None),
                        DOWNSTREAM_NOT_IMPLEMENTED,
                    ),
                    else_=MessagingInboundUpdate.last_error_code,
                )
            )
        )
        session.commit()
        return result.rowcount == 1
