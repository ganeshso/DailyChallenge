"""Transactional challenge settlement and server-side scoring orchestration."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.groups.models import LearningGroup
from app.modules.messaging import repository as outbox_repository
from app.modules.messaging.errors import MessagingProviderError
from app.modules.messaging.identity_models import StudentExternalIdentity
from app.modules.messaging.inbound_repository import acquire_provider_sequence_lock
from app.modules.messaging.models import (
    ChallengeResponse,
    ChallengeResponseFinalization,
    ChallengeResponseHistory,
    MessageOutbox,
    MessagingInboundUpdate,
    ProviderPollAssociation,
)
from app.modules.messaging.providers.telegram import validate_poll_reference
from app.modules.questions.models import QuestionOption
from app.modules.scoring.badges import (
    BadgeDefinitionMismatch,
    BadgeEvidenceMismatch,
    evaluate_settlement_badges,
)
from app.modules.scoring.models import (
    ChallengeScoreSettlement,
    PointTransaction,
    StudentBadge,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import ActiveUserProfile

POLICY_VERSION = "scoring-v1"
CORRECT_POINTS = 10
SEQUENCE_BOUNDARY_CODES = (
    "sequence_boundary_ambiguous",
    "sequence_boundary_unresolved",
)
DEFINITIVE_REJECTIONS = frozenset(
    {
        "poll_identity_definitive_rejection",
        "poll_event_invalid",
        "poll_payload_invalid",
        "poll_challenge_ineligible",
        "poll_participant_ineligible",
        "poll_selection_invalid",
        "poll_selection_mismatch",
    }
)
PROCESSED_RESPONSE_CODES = frozenset({"poll_response_accepted", "poll_response_stale"})


@dataclass(frozen=True, slots=True)
class SettlementResult:
    """A committed settlement and whether this call created it."""

    settlement: ChallengeScoreSettlement
    created: bool


@dataclass(frozen=True, slots=True)
class _Outcome:
    """Validated final scoring evidence for one snapshot participant."""

    student_id: UUID
    response_id: UUID | None
    history_id: UUID | None
    outcome: str
    points: int


def settle_challenge(
    session: Session,
    current: ActiveUserProfile | None,
    challenge_id: UUID,
    *,
    automation_profile_id: UUID | None = None,
) -> SettlementResult:
    """Lock readiness evidence and atomically persist settlement plus ledger.

    Automated calls identify the human grantor explicitly and are accepted only
    when that profile still has active Admin/owned-Teacher authorization through
    the challenge's current, version-bound, unrevoked publication schedule.
    """
    try:
        if (current is None) == (automation_profile_id is None):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "A trusted settlement authorization is required.",
            )
        initial = session.scalar(select(Challenge).where(Challenge.id == challenge_id))
        if initial is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Challenge not found.")
        initial_group = session.scalar(
            select(LearningGroup).where(LearningGroup.id == initial.learning_group_id)
        )
        if initial_group is None:
            raise _not_found()
        settlement_profile_id = (
            current.profile.id if current is not None else automation_profile_id
        )
        automation_grant_version = None
        automation_approver_id = None
        automation_authorizations = None
        if current is not None:
            _authorize_group(current, initial_group)
        if initial.status != "closed" or initial.closed_at is None:
            raise _not_settleable()

        publication_rows = session.execute(
            select(ProviderPollAssociation, MessageOutbox)
            .join(
                MessageOutbox,
                MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
            )
            .where(
                MessageOutbox.challenge_id == initial.id,
                MessageOutbox.event_type == "challenge_published",
            )
        ).all()
        if len(publication_rows) != 1:
            raise _not_ready()
        association, publication = publication_rows[0]
        if (
            publication.delivery_status != "sent"
            or not publication.provider_reference
            or not publication.provider_reference.strip()
            or not association.provider
            or not association.provider_account_id
            or association.publication_outbox_id != publication.id
        ):
            raise _not_ready()
        if association.provider != "telegram":
            raise _not_ready()
        try:
            reference = validate_poll_reference(
                publication.provider_reference, initial.id
            )
        except MessagingProviderError:
            raise _not_ready() from None
        if (
            str(reference.bot_id) != association.provider_account_id
            or reference.poll_id != association.provider_poll_id
            or str(reference.chat_id) != association.provider_chat_id
            or str(reference.message_id) != association.provider_message_id
        ):
            raise _not_ready()

        acquire_provider_sequence_lock(
            session,
            provider=association.provider,
            provider_account_id=association.provider_account_id,
        )
        if current is None:
            (
                automation_grant_version,
                automation_approver_id,
                automation_authorizations,
            ) = _lock_current_automation_grant(
                session,
                challenge_id,
                initial_group,
                automation_profile_id,
            )
        existing = session.scalar(
            select(ChallengeScoreSettlement).where(
                ChallengeScoreSettlement.challenge_id == initial.id
            )
        )
        if existing is not None:
            group = session.scalar(
                select(LearningGroup)
                .where(LearningGroup.id == initial.learning_group_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            challenge = session.scalar(
                select(Challenge)
                .where(Challenge.id == challenge_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            )
            if group is None or challenge is None:
                raise _not_found()
            if current is not None:
                _authorize_group(current, group)
            else:
                _confirm_locked_automation_grant(
                    session,
                    challenge_id,
                    group,
                    automation_profile_id,
                    automation_grant_version,
                    automation_approver_id,
                    automation_authorizations,
                )
            if (
                challenge.status != "closed"
                or challenge.learning_group_id != initial.learning_group_id
                or existing.provider_poll_association_id != association.id
            ):
                raise _not_ready()
            evaluate_settlement_badges(session, existing.id, group.id)
            _stage_correct_congratulations(session, challenge, existing.id)
            session.commit()
            session.refresh(existing)
            return SettlementResult(existing, False)
        if not _readiness_is_clear(session, initial, association):
            raise _not_ready()

        group = session.scalar(
            select(LearningGroup)
            .where(LearningGroup.id == initial.learning_group_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        challenge = session.scalar(
            select(Challenge)
            .where(Challenge.id == challenge_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        if group is None or challenge is None:
            raise _not_found()
        if current is not None:
            _authorize_group(current, group)
        if challenge.status != "closed" or challenge.closed_at is None:
            raise _not_settleable()
        if (
            challenge.learning_group_id != initial.learning_group_id
            or challenge.question_id != initial.question_id
            or challenge.published_at is None
        ):
            raise _not_ready()

        if current is None:
            _confirm_locked_automation_grant(
                session,
                challenge_id,
                group,
                automation_profile_id,
                automation_grant_version,
                automation_approver_id,
                automation_authorizations,
            )

        participants = session.scalars(
            select(ChallengeParticipant)
            .where(ChallengeParticipant.challenge_id == challenge.id)
            .order_by(ChallengeParticipant.student_id)
            .with_for_update()
        ).all()
        if not participants:
            raise _not_ready()
        if challenge.lifecycle_policy_version == "participation-v1":
            outcomes = _validate_and_score_finalizations(
                session, challenge, participants, association.id
            )
        else:
            responses = session.scalars(
                select(ChallengeResponse)
                .where(ChallengeResponse.challenge_id == challenge.id)
                .order_by(ChallengeResponse.student_id)
                .execution_options(populate_existing=True)
                .with_for_update()
            ).all()
            response_by_student = {
                response.student_id: response for response in responses
            }
            if len(response_by_student) != len(responses):
                raise _not_ready()
            outcomes = _validate_and_score_responses(
                session, challenge, participants, response_by_student, association.id
            )
        answered_count = sum(
            item.outcome in {"correct", "incorrect"} for item in outcomes
        )
        correct_count = sum(item.outcome == "correct" for item in outcomes)
        effective_cutoff = min(challenge.closes_at, challenge.closed_at)
        settlement = ChallengeScoreSettlement(
            challenge_id=challenge.id,
            provider_poll_association_id=association.id,
            policy_version=POLICY_VERSION,
            closes_at_snapshot=challenge.closes_at,
            closed_at_snapshot=challenge.closed_at,
            effective_cutoff=effective_cutoff,
            participant_count=len(participants),
            answered_count=answered_count,
            correct_count=correct_count,
            settled_by_user_profile_id=settlement_profile_id,
        )
        session.add(settlement)
        session.flush()
        session.add_all(
            PointTransaction(
                settlement_id=settlement.id,
                challenge_id=challenge.id,
                student_id=item.student_id,
                final_response_id=item.response_id,
                final_response_history_id=item.history_id,
                outcome=item.outcome,
                points=item.points,
            )
            for item in outcomes
        )
        session.flush()
        evaluate_settlement_badges(session, settlement.id, group.id)
        _stage_correct_congratulations(session, challenge, settlement.id)
        session.commit()
        session.refresh(settlement)
        return SettlementResult(settlement, True)
    except HTTPException:
        session.rollback()
        raise
    except BadgeEvidenceMismatch:
        session.rollback()
        raise _not_ready() from None
    except BadgeDefinitionMismatch:
        session.rollback()
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Database is unavailable."
        ) from None
    except SQLAlchemyError:
        session.rollback()
        if current is None:
            # The automation runner must distinguish uncertain persistence from
            # a clean domain rejection and must stop without checkpointing it.
            raise
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Database is unavailable."
        ) from None


def _readiness_is_clear(
    session: Session,
    challenge: Challenge,
    association: ProviderPollAssociation,
) -> bool:
    if challenge.published_at is None or challenge.closed_at is None:
        return False
    cutoff = min(challenge.closes_at, challenge.closed_at)
    account_filter = (
        MessagingInboundUpdate.provider == association.provider,
        MessagingInboundUpdate.provider_account_id == association.provider_account_id,
    )
    candidates = session.scalars(
        select(MessagingInboundUpdate)
        .where(
            *account_filter,
            MessagingInboundUpdate.event_kind == "poll_answer",
            MessagingInboundUpdate.received_at >= challenge.published_at,
            MessagingInboundUpdate.received_at < cutoff,
        )
        .order_by(MessagingInboundUpdate.received_at, MessagingInboundUpdate.id)
    ).all()

    relevant_ids: set[UUID] = set()
    candidate_user_ids: set[str] = set()
    proven_accepted_history_ids: set[UUID] = set()
    for row in candidates:
        payload = row.normalized_payload
        poll_id = payload.get("poll_id") if isinstance(payload, dict) else None
        if row.provider_poll_association_id is not None:
            if row.provider_poll_association_id == association.id:
                relevant_ids.add(row.id)
                if isinstance(poll_id, str) and poll_id != association.provider_poll_id:
                    return False
            elif isinstance(poll_id, str) and poll_id == association.provider_poll_id:
                return False
            else:
                continue
        elif isinstance(poll_id, str) and poll_id:
            if poll_id == association.provider_poll_id:
                relevant_ids.add(row.id)
            else:
                continue
        else:
            if (
                row.status == "processed"
                and row.last_error_code == "poll_response_accepted"
            ):
                history_association_id = session.scalar(
                    select(ChallengeResponseHistory.provider_poll_association_id).where(
                        ChallengeResponseHistory.inbound_update_id == row.id
                    )
                )
                if history_association_id is not None:
                    if history_association_id != association.id:
                        continue
                    proven_accepted_history_ids.add(row.id)
            relevant_ids.add(row.id)
        if isinstance(payload, dict):
            user_id = payload.get("provider_user_id")
            if isinstance(user_id, str):
                candidate_user_ids.add(user_id)

    relevant_poll_receipts = [
        row.received_at for row in candidates if row.id in relevant_ids
    ]
    # Sequence-boundary evidence is account-wide and sticky until reviewed; ordinary
    # poll/proof evidence remains scoped to the challenge receipt window below.
    evidence_filter = [
        MessagingInboundUpdate.last_error_code.in_(SEQUENCE_BOUNDARY_CODES)
    ]
    if relevant_ids:
        evidence_filter.append(MessagingInboundUpdate.id.in_(relevant_ids))
    if candidate_user_ids and relevant_poll_receipts:
        evidence_filter.append(
            and_(
                MessagingInboundUpdate.event_kind == "private_identity_start",
                MessagingInboundUpdate.status.in_(
                    ("pending", "processing", "quarantined")
                ),
                MessagingInboundUpdate.received_at < max(relevant_poll_receipts),
                MessagingInboundUpdate.normalized_payload["provider_user_id"]
                .as_string()
                .in_(candidate_user_ids),
            )
        )
    evidence = session.scalars(
        select(MessagingInboundUpdate)
        .where(*account_filter, or_(*evidence_filter))
        .order_by(
            MessagingInboundUpdate.provider,
            MessagingInboundUpdate.provider_account_id,
            MessagingInboundUpdate.received_at,
            MessagingInboundUpdate.id,
        )
        .with_for_update()
    ).all()
    if any(row.last_error_code in SEQUENCE_BOUNDARY_CODES for row in evidence):
        return False

    locked_by_id = {row.id: row for row in evidence}
    relevant_polls = [locked_by_id[row_id] for row_id in relevant_ids]
    proof_rows = [
        row
        for row in evidence
        if row.event_kind == "private_identity_start"
        and row.status in {"pending", "processing", "quarantined"}
    ]
    for proof in proof_rows:
        proof_payload = proof.normalized_payload
        proof_user_id = (
            proof_payload.get("provider_user_id")
            if isinstance(proof_payload, dict)
            else None
        )
        if not isinstance(proof_user_id, str):
            continue
        if any(
            isinstance(poll.normalized_payload, dict)
            and poll.normalized_payload.get("provider_user_id") == proof_user_id
            and proof.received_at < poll.received_at
            for poll in relevant_polls
        ):
            return False

    for row in relevant_polls:
        payload = row.normalized_payload
        poll_id = payload.get("poll_id") if isinstance(payload, dict) else None
        if (
            row.provider_poll_association_id is None
            and not (isinstance(poll_id, str) and poll_id)
            and row.id not in proven_accepted_history_ids
        ):
            return False
        if row.status in {"pending", "processing", "quarantined"}:
            return False
        if row.status == "rejected":
            if row.last_error_code in DEFINITIVE_REJECTIONS:
                continue
            return False
        if row.status == "processed":
            if row.last_error_code not in PROCESSED_RESPONSE_CODES:
                return False
            if row.last_error_code == "poll_response_accepted":
                history_exists = session.scalar(
                    select(ChallengeResponseHistory.id).where(
                        ChallengeResponseHistory.inbound_update_id == row.id,
                        ChallengeResponseHistory.provider_poll_association_id
                        == association.id,
                    )
                )
                if history_exists is None:
                    return False
            elif challenge.lifecycle_policy_version == "participation-v1":
                history_exists = session.scalar(
                    select(ChallengeResponseHistory.id).where(
                        ChallengeResponseHistory.inbound_update_id == row.id,
                        ChallengeResponseHistory.provider_poll_association_id
                        == association.id,
                    )
                )
                if history_exists is None:
                    return False
            elif row.provider_poll_association_id is None and not (
                isinstance(poll_id, str) and poll_id
            ):
                return False
            continue
        return False
    return True


def _lock_current_automation_grant(
    session: Session,
    challenge_id: UUID,
    group: LearningGroup,
    grantor_id: UUID | None,
) -> tuple[
    int,
    UUID,
    dict[UUID, tuple[str | None, frozenset[ApplicationRole]]],
]:
    """Lock fresh grantor identity and roles before group/challenge row locks."""
    from app.modules.challenges.schedule_models import ChallengePublicationSchedule
    from app.modules.challenges.services import (
        _lock_publication_authorizations,
        _require_automation_group_access,
    )

    schedule = session.scalar(
        select(ChallengePublicationSchedule)
        .where(ChallengePublicationSchedule.challenge_id == challenge_id)
        .execution_options(populate_existing=True)
    )
    if (
        schedule is None
        or grantor_id is None
        or schedule.automation_authorized_by_user_profile_id != grantor_id
        or schedule.approved_by_user_profile_id is None
        or schedule.automation_authorized_at is None
        or schedule.automation_authorized_version != schedule.version
        or schedule.approved_version != schedule.version
        or schedule.automation_revoked_at is not None
        or schedule.status != "published"
    ):
        raise _not_settleable()
    approver_id = schedule.approved_by_user_profile_id
    authorizations = _lock_publication_authorizations(
        session, [grantor_id, approver_id]
    )
    _require_automation_group_access(grantor_id, authorizations, group)
    _require_automation_group_access(approver_id, authorizations, group)
    return schedule.version, approver_id, authorizations


def _confirm_locked_automation_grant(
    session: Session,
    challenge_id: UUID,
    group: LearningGroup,
    grantor_id: UUID | None,
    expected_version: int | None,
    expected_approver_id: UUID | None,
    authorizations: dict[UUID, tuple[str | None, frozenset[ApplicationRole]]] | None,
) -> None:
    """Recheck the schedule after canonical group/challenge locks are held."""
    from app.modules.challenges.schedule_models import ChallengePublicationSchedule
    from app.modules.challenges.services import _require_automation_group_access

    if (
        grantor_id is None
        or expected_version is None
        or expected_approver_id is None
        or authorizations is None
    ):
        raise _not_settleable()
    _require_automation_group_access(grantor_id, authorizations, group)
    _require_automation_group_access(expected_approver_id, authorizations, group)
    schedule = session.scalar(
        select(ChallengePublicationSchedule)
        .where(ChallengePublicationSchedule.challenge_id == challenge_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if (
        schedule is None
        or schedule.automation_authorized_by_user_profile_id != grantor_id
        or schedule.version != expected_version
        or schedule.approved_by_user_profile_id != expected_approver_id
        or schedule.automation_authorized_at is None
        or schedule.automation_authorized_version != schedule.version
        or schedule.approved_version != schedule.version
        or schedule.automation_revoked_at is not None
        or schedule.status != "published"
    ):
        raise _not_settleable()


def _validate_and_score_responses(
    session: Session,
    challenge: Challenge,
    participants: list[ChallengeParticipant],
    response_by_student: dict[UUID, ChallengeResponse],
    association_id: UUID,
) -> list[_Outcome]:
    outcomes: list[_Outcome] = []
    participant_ids = {participant.student_id for participant in participants}
    if not set(response_by_student) <= participant_ids:
        raise _not_ready()
    if challenge.published_at is None or challenge.closed_at is None:
        raise _not_ready()
    effective_cutoff = min(challenge.closes_at, challenge.closed_at)
    for participant in participants:
        response = response_by_student.get(participant.student_id)
        if response is None:
            outcomes.append(
                _Outcome(participant.student_id, None, None, "unanswered", 0)
            )
            continue
        history = session.scalar(
            select(ChallengeResponseHistory)
            .where(
                ChallengeResponseHistory.challenge_id == challenge.id,
                ChallengeResponseHistory.student_id == participant.student_id,
            )
            .order_by(
                ChallengeResponseHistory.sequence_epoch.desc(),
                ChallengeResponseHistory.provider_sequence.desc(),
            )
            .limit(1)
        )
        if (
            history is None
            or history.challenge_response_id != response.id
            or history.inbound_update_id != response.last_inbound_update_id
            or history.provider_poll_association_id != association_id
            or history.sequence_epoch != response.last_sequence_epoch
            or history.provider_sequence != response.last_provider_sequence
            or history.received_at != response.received_at
            or not challenge.published_at <= response.received_at < effective_cutoff
            or not challenge.published_at <= history.received_at < effective_cutoff
            or history.selected_option_index != response.selected_option_index
            or history.selected_question_option_id
            != response.selected_question_option_id
            or history.action != response.status
        ):
            raise _not_ready()
        if response.status == "retracted":
            outcomes.append(
                _Outcome(
                    participant.student_id, response.id, history.id, "retracted", 0
                )
            )
            continue
        if (
            response.status != "answered"
            or response.selected_question_option_id is None
        ):
            raise _not_ready()
        is_correct = session.scalar(
            select(QuestionOption.is_correct).where(
                QuestionOption.id == response.selected_question_option_id,
                QuestionOption.question_id == challenge.question_id,
            )
        )
        if is_correct is None:
            raise _not_ready()
        outcome = "correct" if is_correct else "incorrect"
        outcomes.append(
            _Outcome(
                participant.student_id,
                response.id,
                history.id,
                outcome,
                CORRECT_POINTS if is_correct else 0,
            )
        )
    return outcomes


def _validate_and_score_finalizations(
    session: Session,
    challenge: Challenge,
    participants: list[ChallengeParticipant],
    association_id: UUID,
) -> list[_Outcome]:
    """Score only immutable terminal evidence for a participation-v1 challenge."""
    if challenge.lifecycle_policy_version != "participation-v1":
        raise _not_ready()
    rows = session.scalars(
        select(ChallengeResponseFinalization)
        .where(ChallengeResponseFinalization.challenge_id == challenge.id)
        .order_by(ChallengeResponseFinalization.student_id)
        .with_for_update()
    ).all()
    by_student = {row.student_id: row for row in rows}
    if len(by_student) != len(rows) or set(by_student) != {
        participant.student_id for participant in participants
    }:
        raise _not_ready()
    if (
        challenge.published_at is None
        or challenge.closed_at is None
        or challenge.answer_revision_minutes is None
    ):
        raise _not_ready()
    effective_cutoff = min(challenge.closes_at, challenge.closed_at)
    association = session.scalar(
        select(ProviderPollAssociation)
        .join(
            MessageOutbox,
            MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
        )
        .where(
            ProviderPollAssociation.id == association_id,
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_published",
            MessageOutbox.delivery_status == "sent",
        )
    )
    if association is None:
        raise _not_ready()
    provider_account_id = association.provider_account_id
    settlement_now = session.scalar(select(func.clock_timestamp()))
    outcomes: list[_Outcome] = []
    for participant in participants:
        finalization = by_student[participant.student_id]
        if (
            finalization.lifecycle_policy_version != "participation-v1"
            or finalization.outcome not in {"answered", "withdrawn", "unanswered"}
            or finalization.finalized_at > settlement_now
        ):
            raise _not_ready()
        histories = session.scalars(
            select(ChallengeResponseHistory)
            .where(
                ChallengeResponseHistory.challenge_id == challenge.id,
                ChallengeResponseHistory.student_id == participant.student_id,
            )
            .order_by(
                ChallengeResponseHistory.received_at,
                ChallengeResponseHistory.sequence_epoch,
                ChallengeResponseHistory.provider_sequence,
            )
            .with_for_update()
        ).all()
        valid_histories: list[ChallengeResponseHistory] = []
        for history in histories:
            inbound = session.get(MessagingInboundUpdate, history.inbound_update_id)
            identity = session.get(
                StudentExternalIdentity, history.external_identity_id
            )
            expected_error = (
                "poll_response_accepted"
                if history.acceptance_disposition == "applied_current"
                else "poll_response_stale"
            )
            if (
                history.acceptance_disposition
                not in {"applied_current", "stale_sequence"}
                or history.provider_poll_association_id != association_id
                or not challenge.published_at <= history.received_at
                or inbound is None
                or inbound.provider != "telegram"
                or inbound.provider_account_id != provider_account_id
                or inbound.provider_poll_association_id != association_id
                or inbound.event_kind != "poll_answer"
                or inbound.status != "processed"
                or inbound.last_error_code != expected_error
                or inbound.received_at != history.received_at
                or inbound.sequence_epoch != history.sequence_epoch
                or inbound.provider_sequence != history.provider_sequence
                or identity is None
                or identity.student_id != participant.student_id
                or identity.provider != "telegram"
                or identity.provider_account_id != provider_account_id
                or identity.verified_at >= history.received_at
                or (
                    identity.revoked_at is not None
                    and history.received_at >= identity.revoked_at
                )
                or (
                    history.action == "answered"
                    and (
                        history.selected_option_index is None
                        or history.selected_option_index
                        >= len(association.option_id_order)
                        or association.option_id_order[history.selected_option_index]
                        != str(history.selected_question_option_id)
                        or session.scalar(
                            select(QuestionOption.id).where(
                                QuestionOption.id
                                == history.selected_question_option_id,
                                QuestionOption.question_id == challenge.question_id,
                            )
                        )
                        is None
                    )
                )
            ):
                raise _not_ready()
            valid_histories.append(history)

        eligible_histories = [
            history
            for history in valid_histories
            if history.received_at < effective_cutoff
        ]
        first_answer = min(
            (
                history.received_at
                for history in eligible_histories
                if history.action == "answered"
            ),
            default=None,
        )
        if first_answer is None:
            if (
                finalization.outcome != "unanswered"
                or any(
                    value is not None
                    for value in (
                        finalization.first_valid_received_at,
                        finalization.revision_deadline_at,
                        finalization.final_response_history_id,
                    )
                )
                or finalization.finalized_at < effective_cutoff
            ):
                raise _not_ready()
            outcomes.append(
                _Outcome(participant.student_id, None, None, "unanswered", 0)
            )
            continue
        expected_deadline = min(
            first_answer + timedelta(minutes=challenge.answer_revision_minutes),
            effective_cutoff,
        )
        if (
            finalization.first_valid_received_at != first_answer
            or finalization.revision_deadline_at != expected_deadline
            or finalization.finalized_at < expected_deadline
        ):
            raise _not_ready()
        eligible_histories = [
            history
            for history in eligible_histories
            if history.received_at < expected_deadline
        ]
        if not eligible_histories:
            raise _not_ready()
        maximum_sequence = max(
            (history.sequence_epoch, history.provider_sequence)
            for history in eligible_histories
        )
        terminal_histories = [
            history
            for history in eligible_histories
            if (history.sequence_epoch, history.provider_sequence) == maximum_sequence
        ]
        if len(terminal_histories) != 1:
            raise _not_ready()
        history = terminal_histories[0]
        if (
            history.id != finalization.final_response_history_id
            or (history.action == "answered" and finalization.outcome != "answered")
            or (history.action == "retracted" and finalization.outcome != "withdrawn")
        ):
            raise _not_ready()
        if history.action == "retracted":
            outcomes.append(
                _Outcome(
                    participant.student_id,
                    history.challenge_response_id,
                    history.id,
                    "retracted",
                    0,
                )
            )
            continue
        is_correct = session.scalar(
            select(QuestionOption.is_correct).where(
                QuestionOption.id == history.selected_question_option_id,
                QuestionOption.question_id == challenge.question_id,
            )
        )
        if is_correct is None:
            raise _not_ready()
        outcomes.append(
            _Outcome(
                participant.student_id,
                history.challenge_response_id,
                history.id,
                "correct" if is_correct else "incorrect",
                CORRECT_POINTS if is_correct else 0,
            )
        )
    return outcomes


def _stage_correct_congratulations(
    session: Session, challenge: Challenge, settlement_id: UUID
) -> int:
    """Stage one provider-neutral intent for each correct settled participant."""
    if challenge.lifecycle_policy_version != "participation-v1":
        return 0
    ledgers = session.scalars(
        select(PointTransaction)
        .where(
            PointTransaction.settlement_id == settlement_id,
            PointTransaction.challenge_id == challenge.id,
            PointTransaction.outcome == "correct",
            PointTransaction.points > 0,
        )
        .order_by(PointTransaction.student_id)
    ).all()
    staged = 0
    for ledger in ledgers:
        if (
            session.scalar(
                select(MessageOutbox.id).where(
                    MessageOutbox.challenge_id == challenge.id,
                    MessageOutbox.student_id == ledger.student_id,
                    MessageOutbox.event_type == "private_correct_congratulations",
                )
            )
            is not None
            or ledger.final_response_history_id is None
        ):
            continue
        history = session.get(
            ChallengeResponseHistory, ledger.final_response_history_id
        )
        if (
            history is None
            or history.challenge_id != challenge.id
            or history.student_id != ledger.student_id
            or history.action != "answered"
        ):
            continue
        association = session.get(
            ProviderPollAssociation, history.provider_poll_association_id
        )
        identity = session.get(StudentExternalIdentity, history.external_identity_id)
        if (
            association is None
            or association.challenge_id != challenge.id
            or identity is None
            or identity.student_id != ledger.student_id
            or identity.provider != association.provider
            or identity.provider_account_id != association.provider_account_id
        ):
            continue
        finalization = session.scalar(
            select(ChallengeResponseFinalization).where(
                ChallengeResponseFinalization.challenge_id == challenge.id,
                ChallengeResponseFinalization.student_id == ledger.student_id,
                ChallengeResponseFinalization.lifecycle_policy_version
                == "participation-v1",
                ChallengeResponseFinalization.outcome == "answered",
                ChallengeResponseFinalization.final_response_history_id == history.id,
            )
        )
        if finalization is None:
            continue
        badge_names = session.scalars(
            select(StudentBadge.badge_code)
            .where(
                StudentBadge.triggering_settlement_id == settlement_id,
                StudentBadge.student_id == ledger.student_id,
            )
            .order_by(StudentBadge.badge_code.asc())
        ).all()
        text = f"Congratulations! You earned {ledger.points} points."
        readable = {"daily_star": "Daily Star", "maths_explorer": "Maths Explorer"}
        earned = [readable[name] for name in badge_names if name in readable]
        if earned:
            text += " You also earned: " + ", ".join(earned) + "."
        key = f"private-correct-congratulations:{challenge.id}:{ledger.student_id}"
        outbox_repository.add_event(
            session,
            challenge_id=challenge.id,
            provider_poll_association_id=association.id,
            student_id=ledger.student_id,
            finalization_id=finalization.id,
            event_type="private_correct_congratulations",
            idempotency_key=key,
            payload={
                "challenge_id": str(challenge.id),
                "student_id": str(ledger.student_id),
                "history_id": str(history.id),
                "identity_id": str(identity.id),
                "provider_poll_association_id": str(association.id),
                "text": text,
                "idempotency_key": key,
            },
        )
        staged += 1
    return staged


def _authorize_group(current: ActiveUserProfile, group: LearningGroup) -> None:
    if ApplicationRole.ADMIN in current.roles:
        return
    if (
        ApplicationRole.TEACHER not in current.roles
        or group.owner_user_profile_id != current.profile.id
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden.")


def _not_settleable() -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, "challenge_not_settleable")


def _not_ready() -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, "settlement_not_ready")


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Challenge not found.")
