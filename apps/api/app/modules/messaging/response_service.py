"""Atomically persist validated response intents and inbox completion."""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.challenges.models import Challenge
from app.modules.messaging.inbound_repository import (
    InboundClaim,
)
from app.modules.messaging.models import (
    ChallengeResponse,
    ChallengeResponseHistory,
    MessagingInboundUpdate,
)
from app.modules.messaging.response_resolution import (
    ValidatedResponseIntent,
    resolve_poll_answer_in_session,
)
from app.modules.questions.models import QuestionOption


@dataclass(frozen=True)
class ResponseProcessingResult:
    """Internal processing status and private server-side evaluation."""

    claim_owned: bool
    disposition: Literal[
        "accepted", "stale", "rejected", "quarantined", "deferred", "claim_lost"
    ]
    is_correct: bool | None = None


def process_poll_answer_claim(
    session_factory: sessionmaker[Session],
    settings: Settings,
    claim: InboundClaim,
) -> ResponseProcessingResult:
    """Process and commit one poll answer without exposing correctness."""
    with session_factory() as session:
        result = process_poll_answer_in_session(session, settings, claim)
        if not result.claim_owned:
            session.rollback()
            return result
        session.commit()
        return result


def process_poll_answer_in_session(
    session: Session,
    settings: Settings,
    claim: InboundClaim,
) -> ResponseProcessingResult:
    """Use DC-67 validation and persist response/history/inbox atomically."""
    resolution = resolve_poll_answer_in_session(session, settings, claim)
    if not resolution.claim_owned:
        return ResponseProcessingResult(False, "claim_lost")
    if resolution.disposition != "intent_ready" or resolution.intent is None:
        return ResponseProcessingResult(True, resolution.disposition)

    return _persist_intent(session, claim, resolution.intent)


def _persist_intent(
    session: Session,
    claim: InboundClaim,
    intent: ValidatedResponseIntent,
) -> ResponseProcessingResult:
    # The resolver already locked this row before domain locks. SQLAlchemy's
    # identity map returns that same locked instance without reversing order.
    inbox = session.get(MessagingInboundUpdate, claim.update_id)
    if (
        inbox is None
        or inbox.status != "processing"
        or inbox.claim_token != claim.claim_token
    ):
        return ResponseProcessingResult(False, "claim_lost")

    response = session.scalar(
        select(ChallengeResponse)
        .where(
            ChallengeResponse.challenge_id == intent.challenge_id,
            ChallengeResponse.student_id == intent.student_id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    incoming_sequence = (intent.sequence_epoch, intent.provider_sequence)
    if response is not None and incoming_sequence <= (
        response.last_sequence_epoch,
        response.last_provider_sequence,
    ):
        lifecycle_policy = session.scalar(
            select(Challenge.lifecycle_policy_version).where(
                Challenge.id == intent.challenge_id
            )
        )
        if lifecycle_policy == "participation-v1":
            _append_history(
                session,
                response,
                intent,
                "stale_sequence",
            )
            _complete_inbox(inbox, "poll_response_stale")
            return ResponseProcessingResult(True, "stale")
        _complete_inbox(inbox, "poll_response_stale")
        return ResponseProcessingResult(True, "stale")

    is_correct = None
    if intent.action == "answer":
        is_correct = session.scalar(
            select(QuestionOption.is_correct).where(
                QuestionOption.id == intent.selected_question_option_id,
                QuestionOption.question_id == intent.question_id,
            )
        )
        if is_correct is None:
            _reject_inbox(inbox, "poll_option_unresolved")
            return ResponseProcessingResult(True, "rejected")

    status = "answered" if intent.action == "answer" else "retracted"
    if response is None:
        response = ChallengeResponse(
            challenge_id=intent.challenge_id,
            student_id=intent.student_id,
            status=status,
            selected_question_option_id=intent.selected_question_option_id,
            selected_option_index=intent.selected_option_index,
            last_inbound_update_id=intent.inbound_update_id,
            last_sequence_epoch=intent.sequence_epoch,
            last_provider_sequence=intent.provider_sequence,
            received_at=intent.received_at,
        )
        session.add(response)
    else:
        response.status = status
        response.selected_question_option_id = intent.selected_question_option_id
        response.selected_option_index = intent.selected_option_index
        response.last_inbound_update_id = intent.inbound_update_id
        response.last_sequence_epoch = intent.sequence_epoch
        response.last_provider_sequence = intent.provider_sequence
        response.received_at = intent.received_at
    session.flush()

    _append_history(session, response, intent, "applied_current")
    _complete_inbox(inbox, "poll_response_accepted")
    return ResponseProcessingResult(True, "accepted", is_correct)


def _append_history(
    session: Session,
    response: ChallengeResponse,
    intent: ValidatedResponseIntent,
    acceptance_disposition: str,
) -> None:
    session.add(
        ChallengeResponseHistory(
            challenge_response_id=response.id,
            challenge_id=intent.challenge_id,
            student_id=intent.student_id,
            inbound_update_id=intent.inbound_update_id,
            external_identity_id=intent.external_identity_id,
            provider_poll_association_id=intent.poll_association_id,
            action="answered" if intent.action == "answer" else "retracted",
            acceptance_disposition=acceptance_disposition,
            selected_option_index=intent.selected_option_index,
            selected_question_option_id=intent.selected_question_option_id,
            sequence_epoch=intent.sequence_epoch,
            provider_sequence=intent.provider_sequence,
            received_at=intent.received_at,
        )
    )
    session.flush()


def _complete_inbox(inbox: MessagingInboundUpdate, error_code: str) -> None:
    inbox.status = "processed"
    inbox.claimed_at = None
    inbox.lease_expires_at = None
    inbox.claim_token = None
    inbox.processed_at = func.clock_timestamp()
    inbox.normalized_payload = None
    inbox.last_error_code = error_code


def _reject_inbox(inbox: MessagingInboundUpdate, error_code: str) -> None:
    inbox.status = "rejected"
    inbox.claimed_at = None
    inbox.lease_expires_at = None
    inbox.claim_token = None
    inbox.processed_at = func.clock_timestamp()
    inbox.normalized_payload = None
    inbox.last_error_code = error_code
