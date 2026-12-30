"""Authoritative provider closure reconciliation and final group handoff."""

import unicodedata
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.messaging import repository as outbox_repository
from app.modules.messaging.inbound_repository import (
    InboundClaim,
    acquire_provider_sequence_lock,
)
from app.modules.messaging.models import (
    ChallengeResponseFinalization,
    MessageOutbox,
    MessagingInboundUpdate,
    ProviderPollAssociation,
    ProviderPollClosureEvidence,
)
from app.modules.questions.models import Question

MAX_POLL_ASSOCIATION_CLAIM_ATTEMPTS = 5
POLL_ASSOCIATION_RETRY_SECONDS = 30
FINAL_GROUP_EXPLANATION_EVENT = "final_group_explanation"


def process_poll_state_claim(
    session_factory: sessionmaker[Session],
    claim: InboundClaim,
    *,
    provider_account_id: str,
) -> bool:
    """Persist a confirmed Telegram poll closure from a verified inbox claim."""
    with session_factory() as session:
        acquire_provider_sequence_lock(
            session, provider="telegram", provider_account_id=provider_account_id
        )
        update = session.scalar(
            select(MessagingInboundUpdate)
            .where(
                MessagingInboundUpdate.id == claim.update_id,
                MessagingInboundUpdate.provider == "telegram",
                MessagingInboundUpdate.provider_account_id == provider_account_id,
                MessagingInboundUpdate.event_kind == "poll_state",
                MessagingInboundUpdate.status == "processing",
                MessagingInboundUpdate.claim_token == claim.claim_token,
            )
            .with_for_update()
        )
        if update is None:
            session.rollback()
            return False
        payload = update.normalized_payload
        poll_id = payload.get("poll_id") if isinstance(payload, dict) else None
        is_closed = payload.get("is_closed") if isinstance(payload, dict) else None
        if not isinstance(poll_id, str) or type(is_closed) is not bool:
            now = session.scalar(select(func.clock_timestamp()))
            _finish_poll_state_update(
                update, "rejected", "poll_state_payload_invalid", processed_at=now
            )
            session.commit()
            return True

        association = session.scalar(
            select(ProviderPollAssociation).where(
                ProviderPollAssociation.provider == "telegram",
                ProviderPollAssociation.provider_account_id == provider_account_id,
                ProviderPollAssociation.provider_poll_id == poll_id,
            )
        )
        if association is None:
            other_account_match = session.scalar(
                select(ProviderPollAssociation.id).where(
                    ProviderPollAssociation.provider == "telegram",
                    ProviderPollAssociation.provider_account_id != provider_account_id,
                    ProviderPollAssociation.provider_poll_id == poll_id,
                )
            )
            if other_account_match is not None:
                now = session.scalar(select(func.clock_timestamp()))
                _finish_poll_state_update(
                    update,
                    "rejected",
                    "poll_state_account_mismatch",
                    processed_at=now,
                )
            elif update.attempt_count < MAX_POLL_ASSOCIATION_CLAIM_ATTEMPTS:
                now = session.scalar(select(func.clock_timestamp()))
                update.status = "pending"
                update.available_at = now + timedelta(
                    seconds=POLL_ASSOCIATION_RETRY_SECONDS
                )
                update.last_error_code = "poll_state_association_pending"
                _clear_poll_state_claim(update)
            else:
                now = session.scalar(select(func.clock_timestamp()))
                _finish_poll_state_update(
                    update,
                    "quarantined",
                    "poll_state_association_unresolved",
                    processed_at=now,
                )
            session.commit()
            return True

        update.provider_poll_association_id = association.id
        now = session.scalar(select(func.clock_timestamp()))
        if not is_closed:
            _finish_poll_state_update(
                update, "processed", "poll_state_open", processed_at=now
            )
            session.commit()
            return True

        challenge = session.scalar(
            select(Challenge)
            .where(Challenge.id == association.challenge_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        publication = session.scalar(
            select(MessageOutbox).where(
                MessageOutbox.id == association.publication_outbox_id,
                MessageOutbox.challenge_id == association.challenge_id,
                MessageOutbox.event_type == "challenge_published",
                MessageOutbox.delivery_status == "sent",
                MessageOutbox.provider_reference.is_not(None),
            )
        )
        if challenge is None or publication is None:
            _finish_poll_state_update(
                update,
                "rejected",
                "poll_state_publication_unverified",
                processed_at=now,
            )
            session.commit()
            return True

        session.add(
            ProviderPollClosureEvidence(
                challenge_id=challenge.id,
                provider_poll_association_id=association.id,
                evidence_source="telegram_poll_update",
                inbound_update_id=update.id,
                observed_at=now,
            )
        )
        _finish_poll_state_update(
            update, "processed", "poll_closed_confirmed", processed_at=now
        )
        session.flush()
        stage_final_group_explanation_if_ready(session, challenge)
        session.commit()
    return True


def stage_final_group_explanation_if_ready(
    session: Session, challenge: Challenge
) -> bool:
    """Atomically stage one solution only after all three readiness gates."""
    if (
        challenge.lifecycle_policy_version != "participation-v1"
        or challenge.status != "closed"
        or challenge.closed_at is None
        or challenge.eligible_participant_count is None
    ):
        return False
    association = session.scalar(
        select(ProviderPollAssociation)
        .join(
            MessageOutbox,
            MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
        )
        .where(
            ProviderPollAssociation.challenge_id == challenge.id,
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_published",
            MessageOutbox.delivery_status == "sent",
            MessageOutbox.provider_reference.is_not(None),
        )
    )
    if association is None:
        return False
    if (
        session.scalar(
            select(ProviderPollClosureEvidence.id).where(
                ProviderPollClosureEvidence.challenge_id == challenge.id,
                ProviderPollClosureEvidence.provider_poll_association_id
                == association.id,
            )
        )
        is None
    ):
        return False
    finalized_count = session.scalar(
        select(func.count(func.distinct(ChallengeResponseFinalization.student_id)))
        .join(
            ChallengeParticipant,
            (
                ChallengeParticipant.challenge_id
                == ChallengeResponseFinalization.challenge_id
            )
            & (
                ChallengeParticipant.student_id
                == ChallengeResponseFinalization.student_id
            ),
        )
        .where(
            ChallengeResponseFinalization.challenge_id == challenge.id,
            ChallengeResponseFinalization.lifecycle_policy_version
            == "participation-v1",
        )
    )
    if finalized_count != challenge.eligible_participant_count:
        return False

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
    if explanation is None:
        return False
    existing = session.scalar(
        select(MessageOutbox.id).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == FINAL_GROUP_EXPLANATION_EVENT,
        )
    )
    if existing is not None:
        return False
    idempotency_key = f"final-group-explanation:{challenge.id}"
    outbox_repository.add_event(
        session,
        challenge_id=challenge.id,
        provider_poll_association_id=association.id,
        event_type=FINAL_GROUP_EXPLANATION_EVENT,
        idempotency_key=idempotency_key,
        payload={
            "challenge_id": str(challenge.id),
            "learning_group_id": str(challenge.learning_group_id),
            "question_id": str(challenge.question_id),
            "provider_poll_association_id": str(association.id),
            "text": explanation,
            "idempotency_key": idempotency_key,
        },
    )
    return True


def _normalize_published_explanation(value: str | None) -> str | None:
    """Match the database's trim set and reject blank or unsafe solution text."""
    if value is None:
        return None
    explanation = value.strip(" \t\n\r\v\f")
    if (
        not explanation
        or len(explanation) > 4096
        or any(
            unicodedata.category(character) == "Cc" and character not in "\n\r\t"
            for character in explanation
        )
    ):
        return None
    return explanation


def _finish_poll_state_update(
    update: MessagingInboundUpdate,
    status: str,
    error_code: str,
    *,
    processed_at: datetime,
) -> None:
    update.status = status
    update.last_error_code = error_code
    update.processed_at = processed_at
    _clear_poll_state_claim(update)


def _clear_poll_state_claim(update: MessagingInboundUpdate) -> None:
    update.claim_token = None
    update.claimed_at = None
    update.lease_expires_at = None
