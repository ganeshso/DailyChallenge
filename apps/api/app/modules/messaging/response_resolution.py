"""Resolve durable poll answers into provider-neutral validated intents."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.groups.models import LearningGroup
from app.modules.messaging.errors import MessagingProviderError
from app.modules.messaging.identity_models import StudentExternalIdentity
from app.modules.messaging.inbound_repository import (
    PROVIDER_TELEGRAM,
    SEQUENCE_BOUNDARY_AMBIGUOUS,
    SEQUENCE_BOUNDARY_UNRESOLVED,
    InboundClaim,
    acquire_provider_sequence_lock,
)
from app.modules.messaging.models import (
    MessageOutbox,
    MessagingInboundUpdate,
    ProviderPollAssociation,
)
from app.modules.messaging.providers.telegram import validate_poll_reference
from app.modules.questions.models import Question, QuestionOption
from app.modules.students.models import Student

RESPONSE_INTENT_DEFERRED = "response_intent_deferred_to_dc68"
ASSOCIATION_RETRY_LIMIT = 5
ASSOCIATION_RETRY_BASE_SECONDS = 15
ASSOCIATION_RETRY_MAX_SECONDS = 120


class ValidatedResponseIntent(BaseModel):
    """Provider-neutral, identity- and eligibility-checked response input."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = Field(min_length=1)
    provider_account_id: str = Field(min_length=1)
    challenge_id: UUID
    question_id: UUID
    student_id: UUID
    external_identity_id: UUID
    poll_association_id: UUID
    publication_outbox_id: UUID
    inbound_update_id: UUID
    sequence_epoch: int = Field(ge=0)
    provider_sequence: int = Field(ge=0)
    received_at: datetime
    action: Literal["answer", "withdraw"]
    selected_question_option_id: UUID | None
    selected_option_index: int | None = Field(default=None, ge=0, le=11)

    @model_validator(mode="after")
    def validate_action_selection(self) -> "ValidatedResponseIntent":
        if self.action == "answer":
            if (
                self.selected_question_option_id is None
                or self.selected_option_index is None
            ):
                raise ValueError("answered intent requires one option")
        elif (
            self.selected_question_option_id is not None
            or self.selected_option_index is not None
        ):
            raise ValueError("withdrawal intent cannot select an option")
        return self


@dataclass(frozen=True)
class PollAnswerResolution:
    """Safe one-shot result; valid intents leave the inbox unresolved for DC-68."""

    claim_owned: bool
    disposition: Literal[
        "intent_ready", "deferred", "rejected", "quarantined", "claim_lost"
    ]
    intent: ValidatedResponseIntent | None = None


class _ResolutionFailure(Exception):
    def __init__(
        self, code: str, *, quarantine: bool = False, retryable: bool = False
    ) -> None:
        self.code = code
        self.quarantine = quarantine
        self.retryable = retryable


def resolve_poll_answer_in_session(
    session: Session, settings: Settings, claim: InboundClaim
) -> PollAnswerResolution:
    """Resolve within a caller-owned transaction for DC-68 atomic handoff."""
    if settings.telegram_webhook_bot_id is not None:
        acquire_provider_sequence_lock(
            session,
            provider=PROVIDER_TELEGRAM,
            provider_account_id=str(settings.telegram_webhook_bot_id),
        )
    else:
        return PollAnswerResolution(False, "claim_lost")
    claim_hint = session.execute(
        select(
            MessagingInboundUpdate.provider,
            MessagingInboundUpdate.provider_account_id,
            MessagingInboundUpdate.event_kind,
            MessagingInboundUpdate.normalized_payload,
        ).where(
            MessagingInboundUpdate.id == claim.update_id,
            MessagingInboundUpdate.status == "processing",
            MessagingInboundUpdate.claim_token == claim.claim_token,
        )
    ).one_or_none()
    if claim_hint is not None:
        hint_provider, hint_account, hint_kind, hint_payload = claim_hint
        hint_poll_id = (
            hint_payload.get("poll_id") if isinstance(hint_payload, dict) else None
        )
        if (
            hint_provider == PROVIDER_TELEGRAM
            and hint_kind == "poll_answer"
            and isinstance(hint_poll_id, str)
        ):
            session.execute(
                select(ProviderPollAssociation.id, MessageOutbox.id)
                .join(
                    MessageOutbox,
                    MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
                )
                .where(
                    ProviderPollAssociation.provider == hint_provider,
                    ProviderPollAssociation.provider_account_id == hint_account,
                    ProviderPollAssociation.provider_poll_id == hint_poll_id,
                )
            ).first()
    inbox = session.scalar(
        select(MessagingInboundUpdate)
        .where(
            MessagingInboundUpdate.id == claim.update_id,
            MessagingInboundUpdate.status == "processing",
            MessagingInboundUpdate.claim_token == claim.claim_token,
        )
        .with_for_update()
    )
    if inbox is None:
        return PollAnswerResolution(False, "claim_lost")
    if (
        inbox.provider == PROVIDER_TELEGRAM
        and inbox.event_kind == "poll_answer"
        and inbox.provider_account_id != str(settings.telegram_webhook_bot_id)
    ):
        _finish_inbox(inbox, "poll_event_invalid", quarantine=False)
        return PollAnswerResolution(True, "rejected")
    try:
        intent = _build_intent(session, settings, inbox)
    except _ResolutionFailure as failure:
        if failure.retryable:
            if inbox.attempt_count >= ASSOCIATION_RETRY_LIMIT:
                error_code = (
                    "poll_identity_proof_retry_exhausted"
                    if failure.code == "poll_identity_proof_pending"
                    else "poll_association_unresolved"
                )
                _finish_inbox(inbox, error_code, quarantine=True)
                return PollAnswerResolution(True, "quarantined")
            _defer_inbox(inbox, failure.code)
            return PollAnswerResolution(True, "deferred")
        _finish_inbox(inbox, failure.code, quarantine=failure.quarantine)
        disposition = "quarantined" if failure.quarantine else "rejected"
        return PollAnswerResolution(True, disposition)

    inbox.last_error_code = RESPONSE_INTENT_DEFERRED
    return PollAnswerResolution(True, "intent_ready", intent)


def _build_intent(
    session: Session, settings: Settings, inbox: MessagingInboundUpdate
) -> ValidatedResponseIntent:
    payload = inbox.normalized_payload
    if (
        inbox.provider != PROVIDER_TELEGRAM
        or settings.telegram_webhook_bot_id is None
        or inbox.event_kind != "poll_answer"
        or not isinstance(payload, dict)
    ):
        raise _ResolutionFailure("poll_event_invalid")
    boundary = session.scalar(
        select(MessagingInboundUpdate.id)
        .where(
            MessagingInboundUpdate.provider == PROVIDER_TELEGRAM,
            MessagingInboundUpdate.provider_account_id == inbox.provider_account_id,
            MessagingInboundUpdate.last_error_code == SEQUENCE_BOUNDARY_AMBIGUOUS,
        )
        .limit(1)
    )
    if boundary is not None:
        raise _ResolutionFailure(SEQUENCE_BOUNDARY_UNRESOLVED, quarantine=True)
    if inbox.provider_sequence is None:
        raise _ResolutionFailure(SEQUENCE_BOUNDARY_AMBIGUOUS, quarantine=True)

    poll_id = payload.get("poll_id")
    provider_user_id = payload.get("provider_user_id")
    option_indexes = payload.get("option_ids")
    persistent_ids = payload.get("option_persistent_ids")
    if (
        not isinstance(poll_id, str)
        or not poll_id
        or not isinstance(provider_user_id, str)
        or not provider_user_id.isascii()
        or not provider_user_id.isdecimal()
        or provider_user_id.startswith("0")
        or not isinstance(option_indexes, list)
        or not isinstance(persistent_ids, list)
        or len(option_indexes) != len(persistent_ids)
        or any(
            type(index) is not int or not 0 <= index <= 11 for index in option_indexes
        )
        or any(not isinstance(value, str) or not value for value in persistent_ids)
    ):
        raise _ResolutionFailure("poll_payload_invalid")

    if inbox.provider_poll_association_id is not None:
        association_id = inbox.provider_poll_association_id
        publication_may_finalize = False
    else:
        association_id_query = (
            select(ProviderPollAssociation.id)
            .where(
                ProviderPollAssociation.provider == inbox.provider,
                ProviderPollAssociation.provider_account_id
                == inbox.provider_account_id,
                ProviderPollAssociation.provider_poll_id == poll_id,
            )
            .limit(1)
            .scalar_subquery()
        )
        publication_in_flight = exists(
            select(MessageOutbox.id).where(
                MessageOutbox.event_type == "challenge_published",
                MessageOutbox.delivery_status == "processing",
            )
        )
        association_id, publication_may_finalize = session.execute(
            select(association_id_query, publication_in_flight)
        ).one()
    if association_id is None:
        if publication_may_finalize:
            raise _ResolutionFailure("poll_publication_pending", retryable=True)
        raise _ResolutionFailure("poll_association_unresolved", quarantine=True)
    associations = session.execute(
        select(ProviderPollAssociation, MessageOutbox)
        .join(
            MessageOutbox,
            MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
        )
        .where(ProviderPollAssociation.id == association_id)
    ).all()
    if len(associations) != 1:
        raise _ResolutionFailure("poll_association_unresolved", quarantine=True)
    association, publication = associations[0]
    if (
        publication.event_type != "challenge_published"
        or publication.delivery_status != "sent"
        or not publication.provider_reference
    ):
        raise _ResolutionFailure("poll_association_unresolved", quarantine=True)

    try:
        reference = validate_poll_reference(
            publication.provider_reference, publication.challenge_id
        )
    except MessagingProviderError:
        raise _ResolutionFailure("poll_reference_invalid", quarantine=True) from None
    if (
        str(reference.bot_id) != association.provider_account_id
        or reference.poll_id != association.provider_poll_id
        or poll_id != association.provider_poll_id
        or str(reference.chat_id) != association.provider_chat_id
        or str(reference.message_id) != association.provider_message_id
    ):
        raise _ResolutionFailure("poll_reference_mismatch", quarantine=True)

    if inbox.provider_poll_association_id is not None:
        if inbox.provider_poll_association_id != association.id:
            raise _ResolutionFailure("poll_association_mismatch", quarantine=True)
    else:
        inbox.provider_poll_association_id = association.id
        session.flush()

    challenge_hint = session.get(Challenge, publication.challenge_id)
    if challenge_hint is None:
        raise _ResolutionFailure("poll_publication_invalid", quarantine=True)

    valid_identities = session.scalars(
        select(StudentExternalIdentity).where(
            StudentExternalIdentity.provider == inbox.provider,
            StudentExternalIdentity.provider_account_id == inbox.provider_account_id,
            StudentExternalIdentity.provider_user_id == provider_user_id,
            StudentExternalIdentity.verified_at < inbox.received_at,
            or_(
                StudentExternalIdentity.revoked_at.is_(None),
                inbox.received_at < StudentExternalIdentity.revoked_at,
            ),
        )
    ).all()
    if not valid_identities:
        proof_statuses = session.scalars(
            select(MessagingInboundUpdate.status).where(
                MessagingInboundUpdate.provider == inbox.provider,
                MessagingInboundUpdate.provider_account_id == inbox.provider_account_id,
                MessagingInboundUpdate.event_kind == "private_identity_start",
                MessagingInboundUpdate.status.in_(
                    ("pending", "processing", "quarantined")
                ),
                MessagingInboundUpdate.received_at < inbox.received_at,
                MessagingInboundUpdate.normalized_payload[
                    "provider_user_id"
                ].as_string()
                == provider_user_id,
            )
        ).all()
        if "quarantined" in proof_statuses:
            raise _ResolutionFailure("poll_identity_proof_quarantined", quarantine=True)
        if proof_statuses:
            raise _ResolutionFailure("poll_identity_proof_pending", retryable=True)
        raise _ResolutionFailure("poll_identity_definitive_rejection")
    if len(valid_identities) != 1:
        raise _ResolutionFailure("poll_identity_ambiguous", quarantine=True)
    identity_hint = valid_identities[0]

    student = session.scalar(
        select(Student).where(Student.id == identity_hint.student_id).with_for_update()
    )
    if student is None:
        raise _ResolutionFailure("poll_identity_inconsistent", quarantine=True)
    identity = session.scalar(
        select(StudentExternalIdentity)
        .where(StudentExternalIdentity.id == identity_hint.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        identity is None
        or identity.provider != inbox.provider
        or identity.provider_account_id != inbox.provider_account_id
        or identity.provider_user_id != provider_user_id
        or identity.verified_at >= inbox.received_at
        or (
            identity.revoked_at is not None and inbox.received_at >= identity.revoked_at
        )
    ):
        raise _ResolutionFailure("poll_identity_inconsistent", quarantine=True)

    group = session.scalar(
        select(LearningGroup)
        .where(LearningGroup.id == challenge_hint.learning_group_id)
        .with_for_update()
    )
    question = session.scalar(
        select(Question)
        .where(Question.id == challenge_hint.question_id)
        .with_for_update()
    )
    challenge = session.scalar(
        select(Challenge)
        .where(Challenge.id == publication.challenge_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        group is None
        or question is None
        or challenge is None
        or challenge.learning_group_id != group.id
        or challenge.question_id != question.id
        or not _receipt_is_eligible(challenge, inbox.received_at)
    ):
        raise _ResolutionFailure("poll_challenge_ineligible")

    participant = session.scalar(
        select(ChallengeParticipant)
        .where(
            ChallengeParticipant.challenge_id == challenge.id,
            ChallengeParticipant.student_id == student.id,
        )
        .with_for_update()
    )
    if participant is None:
        raise _ResolutionFailure("poll_participant_ineligible")

    option_order = _parse_uuid_list(association.option_id_order)
    provider_map = _parse_uuid_map(association.provider_option_id_map)
    if (
        option_order is None
        or len(option_order) < 2
        or len(option_order) > 12
        or len(set(option_order)) != len(option_order)
    ):
        raise _ResolutionFailure("poll_option_mapping_invalid", quarantine=True)
    if provider_map is None or len(set(provider_map.values())) != len(provider_map):
        raise _ResolutionFailure("poll_option_mapping_invalid", quarantine=True)
    if not set(provider_map.values()) <= set(option_order):
        raise _ResolutionFailure("poll_option_mapping_invalid", quarantine=True)
    question_option_ids = set(
        session.scalars(
            select(QuestionOption.id).where(QuestionOption.question_id == question.id)
        ).all()
    )
    if set(option_order) != question_option_ids:
        raise _ResolutionFailure("poll_option_mapping_invalid", quarantine=True)

    if not option_indexes and not persistent_ids:
        action = "withdraw"
        selected_option_id = None
        selected_option_index = None
    else:
        if len(option_indexes) != 1 or len(persistent_ids) != 1:
            raise _ResolutionFailure("poll_selection_invalid")
        selected_option_index = option_indexes[0]
        if selected_option_index >= len(option_order):
            raise _ResolutionFailure("poll_selection_invalid")
        selected_option_id = option_order[selected_option_index]
        if (
            not provider_map
            or provider_map.get(persistent_ids[0]) != selected_option_id
        ):
            raise _ResolutionFailure("poll_selection_mismatch")
        action = "answer"

    return ValidatedResponseIntent(
        provider=inbox.provider,
        provider_account_id=inbox.provider_account_id,
        challenge_id=challenge.id,
        question_id=question.id,
        student_id=student.id,
        external_identity_id=identity.id,
        poll_association_id=association.id,
        publication_outbox_id=publication.id,
        inbound_update_id=inbox.id,
        sequence_epoch=inbox.sequence_epoch,
        provider_sequence=inbox.provider_sequence,
        received_at=inbox.received_at,
        action=action,
        selected_question_option_id=selected_option_id,
        selected_option_index=selected_option_index,
    )


def _receipt_is_eligible(challenge: Challenge, received_at: datetime) -> bool:
    if challenge.status == "cancelled" or challenge.published_at is None:
        return False
    cutoff = challenge.closes_at
    if challenge.status == "closed":
        if challenge.closed_at is None:
            return False
        cutoff = min(cutoff, challenge.closed_at)
    elif challenge.status != "published":
        return False
    return challenge.published_at <= received_at < cutoff


def _parse_uuid_list(value: object) -> tuple[UUID, ...] | None:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        return None
    try:
        return tuple(UUID(item) for item in value)
    except ValueError:
        return None


def _parse_uuid_map(value: object) -> dict[str, UUID] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, UUID] = {}
    try:
        for key, item in value.items():
            if not isinstance(key, str) or not isinstance(item, str):
                return None
            result[key] = UUID(item)
    except ValueError:
        return None
    return result


def _finish_inbox(
    inbox: MessagingInboundUpdate, error_code: str, *, quarantine: bool
) -> None:
    inbox.status = "quarantined" if quarantine else "rejected"
    inbox.claimed_at = None
    inbox.lease_expires_at = None
    inbox.claim_token = None
    inbox.processed_at = func.clock_timestamp()
    inbox.last_error_code = error_code
    if not quarantine:
        inbox.normalized_payload = None


def _defer_inbox(inbox: MessagingInboundUpdate, error_code: str) -> None:
    """Return a receipt to bounded retry without changing its payload or time."""
    delay_seconds = min(
        ASSOCIATION_RETRY_BASE_SECONDS * 2 ** min(max(inbox.attempt_count - 1, 0), 3),
        ASSOCIATION_RETRY_MAX_SECONDS,
    )
    inbox.status = "pending"
    inbox.claimed_at = None
    inbox.lease_expires_at = None
    inbox.claim_token = None
    inbox.processed_at = None
    inbox.available_at = func.clock_timestamp() + func.make_interval(
        0, 0, 0, 0, 0, 0, delay_seconds
    )
    inbox.last_error_code = error_code
