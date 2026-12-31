"""Manual one-shot finalization from complete immutable receipt evidence."""

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.automation.cursors import (
    advance_candidate_cursor,
    rotating_candidate_page,
)
from app.modules.challenges.lifecycle_service import (
    close_due_participation_challenges,
)
from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.messaging import repository as outbox_repository
from app.modules.messaging.identity_models import (
    StudentExternalIdentity,
    StudentIdentityLinkRequest,
)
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
)
from app.modules.questions.models import Question, QuestionOption

PARTICIPATION_ENCOURAGEMENT_EVENT = "participation_threshold_reached"
PARTICIPATION_ENCOURAGEMENT_TEXT = (
    "Great participation in today's challenge! Keep it up."
)

DEFINITIVE_POLL_REJECTIONS = frozenset(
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
SEQUENCE_AMBIGUITY_CODES = (
    "sequence_boundary_ambiguous",
    "sequence_boundary_unresolved",
)


def finalize_due_response_evidence(
    session_factory: sessionmaker[Session],
    *,
    provider_account_id: str,
    limit: int = 500,
    max_associations: int | None = None,
    max_participant_rows: int | None = None,
    should_continue: Callable[[], bool] | None = None,
) -> int:
    """Finalize due snapshot participants once, after manual inbox processing."""
    if not 1 <= limit <= 500:
        raise ValueError("invalid_finalization_limit")
    finalized = 0
    scanned_participants = 0
    candidate_ids = None
    if max_associations is not None:
        if not 1 <= max_associations <= 25:
            raise ValueError("invalid_finalization_association_limit")
        candidate_ids = rotating_candidate_page(
            session_factory,
            stage_key="finalization",
            candidate_key=Challenge.id,
            statement=(
                select(Challenge.id)
                .join(MessageOutbox, MessageOutbox.challenge_id == Challenge.id)
                .join(
                    ProviderPollAssociation,
                    ProviderPollAssociation.publication_outbox_id == MessageOutbox.id,
                )
                .where(
                    ProviderPollAssociation.provider == "telegram",
                    ProviderPollAssociation.provider_account_id == provider_account_id,
                    MessageOutbox.event_type == "challenge_published",
                    MessageOutbox.delivery_status == "sent",
                    Challenge.lifecycle_policy_version == "participation-v1",
                    Challenge.status.in_(("published", "closed")),
                )
                .distinct()
            ),
            limit=max_associations,
            advance=False,
        )
        if should_continue is not None and not should_continue():
            return 0
    participant_pages: dict[UUID, list[UUID]] = {}
    if max_participant_rows is not None and candidate_ids:
        if not 1 <= max_participant_rows <= 200:
            raise ValueError("invalid_finalization_participant_limit")
        rows_per_association = max(1, max_participant_rows // len(candidate_ids))
        remaining = max_participant_rows
        for challenge_id in candidate_ids:
            if should_continue is not None and not should_continue():
                break
            page_limit = min(rows_per_association, remaining)
            if page_limit <= 0:
                break
            participant_pages[challenge_id] = rotating_candidate_page(
                session_factory,
                stage_key=f"finalization-participants:{challenge_id}",
                candidate_key=ChallengeParticipant.student_id,
                statement=select(ChallengeParticipant.student_id).where(
                    ChallengeParticipant.challenge_id == challenge_id
                ),
                limit=page_limit,
                advance=False,
            )
            remaining -= len(participant_pages[challenge_id])
    if should_continue is not None and not should_continue():
        return 0
    with session_factory() as session:
        acquire_provider_sequence_lock(
            session, provider="telegram", provider_account_id=provider_account_id
        )
        association_statement = (
            select(ProviderPollAssociation, MessageOutbox)
            .join(
                MessageOutbox,
                MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
            )
            .join(Challenge, Challenge.id == MessageOutbox.challenge_id)
            .where(
                ProviderPollAssociation.provider == "telegram",
                ProviderPollAssociation.provider_account_id == provider_account_id,
                MessageOutbox.event_type == "challenge_published",
                MessageOutbox.delivery_status == "sent",
                Challenge.lifecycle_policy_version == "participation-v1",
                Challenge.status.in_(("published", "closed")),
            )
            .order_by(Challenge.id)
        )
        if max_associations is not None:
            association_statement = association_statement.where(
                Challenge.id.in_(candidate_ids or [])
            )
        if max_participant_rows is not None and not 1 <= max_participant_rows <= 200:
            raise ValueError("invalid_finalization_participant_limit")
        associations = session.execute(association_statement).all()
        automation_challenges: dict[UUID, Challenge] = {}
        automation_participants: dict[UUID, list[ChallengeParticipant]] = {}
        if max_associations is not None:
            candidate_order = {
                challenge_id: index
                for index, challenge_id in enumerate(candidate_ids or [])
            }
            associations.sort(key=lambda pair: candidate_order[pair[1].challenge_id])
            # Acquire challenge locks by challenge UUID, then each challenge's
            # participant locks by student UUID. Page order is restored only
            # after these established database lock orders are complete.
            for challenge_id in sorted(candidate_order):
                challenge = session.scalar(
                    select(Challenge)
                    .where(Challenge.id == challenge_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if challenge is None:
                    continue
                automation_challenges[challenge_id] = challenge
                selected_students = participant_pages.get(challenge_id, [])
                locked_participants = session.scalars(
                    select(ChallengeParticipant)
                    .where(
                        ChallengeParticipant.challenge_id == challenge_id,
                        ChallengeParticipant.student_id.in_(selected_students),
                    )
                    .order_by(ChallengeParticipant.student_id)
                    .with_for_update()
                ).all()
                participant_order = {
                    student_id: index
                    for index, student_id in enumerate(selected_students)
                }
                locked_participants.sort(
                    key=lambda participant: participant_order[participant.student_id]
                )
                automation_participants[challenge_id] = locked_participants
        for association, publication in associations:
            if should_continue is not None and not should_continue():
                break
            challenge = (
                automation_challenges.get(publication.challenge_id)
                if max_associations is not None
                else session.scalar(
                    select(Challenge)
                    .where(Challenge.id == publication.challenge_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if (
                challenge is None
                or challenge.published_at is None
                or challenge.answer_revision_minutes is None
            ):
                if max_associations is not None:
                    advance_candidate_cursor(
                        session, "finalization", publication.challenge_id
                    )
                continue
            cutoff = (
                min(challenge.closes_at, challenge.closed_at)
                if challenge.closed_at is not None
                else challenge.closes_at
            )
            now = session.scalar(select(func.clock_timestamp()))
            if max_participant_rows is not None:
                remaining = max_participant_rows - scanned_participants
                if remaining <= 0:
                    break
                participants = automation_participants.get(challenge.id, [])
            else:
                participants = session.scalars(
                    select(ChallengeParticipant)
                    .where(ChallengeParticipant.challenge_id == challenge.id)
                    .order_by(ChallengeParticipant.student_id)
                    .with_for_update()
                ).all()
            limit_reached = False
            for participant in participants:
                if should_continue is not None and not should_continue():
                    limit_reached = True
                    break
                scanned_participants += 1
                participant_stage = f"finalization-participants:{challenge.id}"
                existing = session.scalar(
                    select(ChallengeResponseFinalization.id).where(
                        ChallengeResponseFinalization.challenge_id == challenge.id,
                        ChallengeResponseFinalization.student_id
                        == participant.student_id,
                    )
                )
                if existing is not None:
                    if max_participant_rows is not None:
                        advance_candidate_cursor(
                            session, participant_stage, participant.student_id
                        )
                    continue
                histories = session.scalars(
                    select(ChallengeResponseHistory)
                    .where(
                        ChallengeResponseHistory.challenge_id == challenge.id,
                        ChallengeResponseHistory.student_id == participant.student_id,
                        ChallengeResponseHistory.provider_poll_association_id
                        == association.id,
                        ChallengeResponseHistory.received_at >= challenge.published_at,
                        ChallengeResponseHistory.received_at < cutoff,
                    )
                    .order_by(
                        ChallengeResponseHistory.sequence_epoch,
                        ChallengeResponseHistory.provider_sequence,
                    )
                ).all()
                first_answer_at = min(
                    (
                        history.received_at
                        for history in histories
                        if history.action == "answered"
                    ),
                    default=None,
                )
                deadline = (
                    min(
                        first_answer_at
                        + timedelta(minutes=challenge.answer_revision_minutes),
                        cutoff,
                    )
                    if first_answer_at is not None
                    else None
                )
                evidence_limit = deadline or cutoff
                if now < evidence_limit or _has_unresolved_evidence(
                    session,
                    challenge=challenge,
                    association=association,
                    student_id=participant.student_id,
                    evidence_limit=evidence_limit,
                    provider_account_id=provider_account_id,
                ):
                    if max_participant_rows is not None:
                        advance_candidate_cursor(
                            session, participant_stage, participant.student_id
                        )
                    continue
                if first_answer_at is None:
                    finalization = ChallengeResponseFinalization(
                        challenge_id=challenge.id,
                        student_id=participant.student_id,
                        outcome="unanswered",
                        lifecycle_policy_version="participation-v1",
                    )
                else:
                    eligible = [
                        history
                        for history in histories
                        if history.received_at < deadline
                    ]
                    if not eligible:
                        if max_participant_rows is not None:
                            advance_candidate_cursor(
                                session, participant_stage, participant.student_id
                            )
                        continue
                    maximum = max(
                        (history.sequence_epoch, history.provider_sequence)
                        for history in eligible
                    )
                    terminal = [
                        history
                        for history in eligible
                        if (history.sequence_epoch, history.provider_sequence)
                        == maximum
                    ]
                    if len(terminal) != 1:
                        if max_participant_rows is not None:
                            advance_candidate_cursor(
                                session, participant_stage, participant.student_id
                            )
                        continue
                    selected = terminal[0]
                    finalization = ChallengeResponseFinalization(
                        challenge_id=challenge.id,
                        student_id=participant.student_id,
                        first_valid_received_at=first_answer_at,
                        revision_deadline_at=deadline,
                        outcome=(
                            "answered" if selected.action == "answered" else "withdrawn"
                        ),
                        final_response_history_id=selected.id,
                        lifecycle_policy_version="participation-v1",
                    )
                session.add(finalization)
                session.flush()
                finalized += 1
                if max_participant_rows is not None:
                    advance_candidate_cursor(
                        session, participant_stage, participant.student_id
                    )
                if finalized >= limit:
                    limit_reached = True
                    break
            if challenge.status == "closed" or challenge.closed_at is not None:
                outbox_repository.suppress_pending_participation_encouragement(
                    session, challenge.id
                )
                stage_final_group_explanation_if_ready(session, challenge)
            else:
                _stage_due_participation_encouragement(session, challenge)
            _stage_due_incorrect_explanations(
                session,
                challenge,
                student_ids=(
                    participant_pages.get(challenge.id, [])
                    if max_participant_rows is not None
                    else None
                ),
            )
            if limit_reached:
                session.commit()
                break
            if max_associations is not None:
                advance_candidate_cursor(session, "finalization", challenge.id)
        session.commit()
    if should_continue is None or should_continue():
        close_due_participation_challenges(
            session_factory,
            limit=25 if max_associations is not None else 500,
            candidate_limit=100 if max_associations is not None else None,
            should_continue=should_continue,
        )
    return finalized


def _participation_encouragement_is_due(
    challenge: Challenge, *, finalized_answered_count: int, now: datetime
) -> bool:
    """Use only frozen publication counts, settings, and finalized outcomes."""
    if (
        challenge.lifecycle_policy_version != "participation-v1"
        or challenge.status != "published"
        or challenge.closed_at is not None
        or challenge.published_at is None
        or challenge.participation_evaluation_delay_minutes is None
        or challenge.participation_required_count is None
        or challenge.early_completion_required_count is None
        or now >= challenge.closes_at
        or now
        < challenge.published_at
        + timedelta(minutes=challenge.participation_evaluation_delay_minutes)
        or finalized_answered_count < challenge.participation_required_count
        or finalized_answered_count >= challenge.early_completion_required_count
    ):
        return False
    return True


def _stage_due_participation_encouragement(
    session: Session, challenge: Challenge
) -> bool:
    """Persist one non-revealing group intent; DC-81 owns its delivery."""
    now = session.scalar(select(func.clock_timestamp()))
    finalized_answered_count = session.scalar(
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
            ChallengeResponseFinalization.outcome == "answered",
        )
    )
    if not _participation_encouragement_is_due(
        challenge,
        finalized_answered_count=finalized_answered_count,
        now=now,
    ):
        return False
    existing = session.scalar(
        select(MessageOutbox.id).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == PARTICIPATION_ENCOURAGEMENT_EVENT,
        )
    )
    if existing is not None:
        return False
    idempotency_key = f"participation-threshold-reached:{challenge.id}"
    outbox_repository.add_event(
        session,
        challenge_id=challenge.id,
        event_type=PARTICIPATION_ENCOURAGEMENT_EVENT,
        idempotency_key=idempotency_key,
        payload={
            "challenge_id": str(challenge.id),
            "learning_group_id": str(challenge.learning_group_id),
            "text": PARTICIPATION_ENCOURAGEMENT_TEXT,
            "idempotency_key": idempotency_key,
        },
    )
    return True


def _stage_due_incorrect_explanations(
    session: Session,
    challenge: Challenge,
    *,
    student_ids: Sequence[UUID] | None = None,
) -> int:
    """Reevaluate finalized incorrect answers on time and participation progress."""
    statement = (
        select(ChallengeResponseFinalization)
        .where(
            ChallengeResponseFinalization.challenge_id == challenge.id,
            ChallengeResponseFinalization.lifecycle_policy_version
            == "participation-v1",
            ChallengeResponseFinalization.outcome == "answered",
        )
        .order_by(ChallengeResponseFinalization.student_id)
    )
    if student_ids is not None:
        if not student_ids:
            return 0
        statement = statement.where(
            ChallengeResponseFinalization.student_id.in_(student_ids)
        )
    rows = session.scalars(statement).all()
    if student_ids is not None:
        student_order = {
            student_id: index for index, student_id in enumerate(student_ids)
        }
        rows.sort(key=lambda row: student_order[row.student_id])
    return sum(
        _stage_due_incorrect_explanation(session, challenge, row) for row in rows
    )


def _private_incorrect_explanation_is_due(
    *,
    first_valid_received_at: datetime,
    delay_minutes: int,
    finalized_answered_count: int,
    eligible_participant_count: int,
    now: datetime,
) -> bool:
    """Use the frozen per-answer delay or actual complete answered participation."""
    return now >= first_valid_received_at + timedelta(minutes=delay_minutes) or (
        finalized_answered_count == eligible_participant_count
    )


def _stage_due_incorrect_explanation(
    session: Session,
    challenge: Challenge,
    finalization: ChallengeResponseFinalization,
) -> bool:
    """Stage incorrect explanation after immutable evidence and an approved gate."""
    if (
        challenge.lifecycle_policy_version != "participation-v1"
        or challenge.private_explanation_delay_minutes is None
        or challenge.eligible_participant_count is None
        or finalization.outcome != "answered"
        or finalization.lifecycle_policy_version != "participation-v1"
        or finalization.first_valid_received_at is None
        or finalization.final_response_history_id is None
    ):
        return False
    history = session.scalar(
        select(ChallengeResponseHistory).where(
            ChallengeResponseHistory.id == finalization.final_response_history_id,
            ChallengeResponseHistory.challenge_id == challenge.id,
            ChallengeResponseHistory.student_id == finalization.student_id,
            ChallengeResponseHistory.action == "answered",
        )
    )
    if history is None or history.selected_question_option_id is None:
        return False
    association = session.scalar(
        select(ProviderPollAssociation)
        .join(
            MessageOutbox,
            MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
        )
        .where(
            ProviderPollAssociation.id == history.provider_poll_association_id,
            ProviderPollAssociation.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_published",
            MessageOutbox.delivery_status == "sent",
            MessageOutbox.provider_reference.is_not(None),
        )
    )
    if association is None:
        return False
    correct = session.scalar(
        select(QuestionOption.is_correct).where(
            QuestionOption.id == history.selected_question_option_id,
            QuestionOption.question_id == challenge.question_id,
        )
    )
    if correct is not False:
        return False
    question = session.scalar(
        select(Question).where(
            Question.id == challenge.question_id,
            Question.status.in_(("published", "archived")),
        )
    )
    explanation = _normalize_published_explanation(
        question.explanation if question is not None else None
    )
    if explanation is None:
        return False
    now = session.scalar(select(func.clock_timestamp()))
    answered_count = session.scalar(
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
            ChallengeResponseFinalization.outcome == "answered",
        )
    )
    if not _private_incorrect_explanation_is_due(
        first_valid_received_at=finalization.first_valid_received_at,
        delay_minutes=challenge.private_explanation_delay_minutes,
        finalized_answered_count=answered_count or 0,
        eligible_participant_count=challenge.eligible_participant_count,
        now=now,
    ):
        return False
    if (
        session.scalar(
            select(MessageOutbox.id).where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.student_id == finalization.student_id,
                MessageOutbox.event_type == "private_incorrect_explanation",
            )
        )
        is not None
    ):
        return False
    identity = session.get(StudentExternalIdentity, history.external_identity_id)
    if (
        identity is None
        or identity.student_id != finalization.student_id
        or identity.provider != association.provider
        or identity.provider_account_id != association.provider_account_id
    ):
        return False
    key = f"private-incorrect-explanation:{challenge.id}:{finalization.student_id}"
    outbox_repository.add_event(
        session,
        challenge_id=challenge.id,
        provider_poll_association_id=association.id,
        student_id=finalization.student_id,
        finalization_id=finalization.id,
        event_type="private_incorrect_explanation",
        idempotency_key=key,
        payload={
            "challenge_id": str(challenge.id),
            "student_id": str(finalization.student_id),
            "history_id": str(history.id),
            "identity_id": str(identity.id),
            "provider_poll_association_id": str(association.id),
            "text": explanation,
            "idempotency_key": key,
        },
    )
    return True


def _has_unresolved_evidence(
    session: Session,
    *,
    challenge: Challenge,
    association: ProviderPollAssociation,
    student_id: UUID,
    evidence_limit: datetime,
    provider_account_id: str,
) -> bool:
    if (
        session.scalar(
            select(MessagingInboundUpdate.id)
            .where(
                MessagingInboundUpdate.provider == "telegram",
                MessagingInboundUpdate.provider_account_id == provider_account_id,
                MessagingInboundUpdate.last_error_code.in_(SEQUENCE_AMBIGUITY_CODES),
            )
            .limit(1)
        )
        is not None
    ):
        return True

    identities = session.scalars(
        select(StudentExternalIdentity).where(
            StudentExternalIdentity.student_id == student_id,
            StudentExternalIdentity.provider == "telegram",
            StudentExternalIdentity.provider_account_id == provider_account_id,
        )
    ).all()
    provider_user_ids = {identity.provider_user_id for identity in identities}
    pending_requests = session.scalars(
        select(StudentIdentityLinkRequest.credential_digest).where(
            StudentIdentityLinkRequest.student_id == student_id,
            StudentIdentityLinkRequest.provider == "telegram",
            StudentIdentityLinkRequest.provider_account_id == provider_account_id,
            StudentIdentityLinkRequest.status == "pending",
        )
    ).all()
    pending_digests = {digest.hex() for digest in pending_requests}
    pending_proofs = session.scalars(
        select(MessagingInboundUpdate).where(
            MessagingInboundUpdate.provider == "telegram",
            MessagingInboundUpdate.provider_account_id == provider_account_id,
            MessagingInboundUpdate.event_kind == "private_identity_start",
            MessagingInboundUpdate.status.in_(("pending", "processing", "quarantined")),
            MessagingInboundUpdate.received_at < evidence_limit,
        )
    ).all()
    proof_user_ids: set[str] = set()
    for proof in pending_proofs:
        payload = proof.normalized_payload
        if (
            isinstance(payload, dict)
            and payload.get("link_token_digest") in pending_digests
            and isinstance(payload.get("provider_user_id"), str)
        ):
            proof_user_ids.add(payload["provider_user_id"])
    provider_user_ids.update(proof_user_ids)

    inbox_rows = session.scalars(
        select(MessagingInboundUpdate)
        .where(
            MessagingInboundUpdate.provider == "telegram",
            MessagingInboundUpdate.provider_account_id == provider_account_id,
            MessagingInboundUpdate.event_kind == "poll_answer",
            MessagingInboundUpdate.received_at >= challenge.published_at,
            MessagingInboundUpdate.received_at < evidence_limit,
        )
        .order_by(MessagingInboundUpdate.received_at, MessagingInboundUpdate.id)
    ).all()
    for row in inbox_rows:
        payload = row.normalized_payload
        poll_id = payload.get("poll_id") if isinstance(payload, dict) else None
        history_rows = session.scalars(
            select(ChallengeResponseHistory).where(
                ChallengeResponseHistory.inbound_update_id == row.id
            )
        ).all()

        # Match DC-73's relevance rules: a known different poll is unrelated;
        # a missing poll reference remains potentially relevant unless history
        # proves which immutable association received it.
        if row.provider_poll_association_id == association.id:
            if isinstance(poll_id, str) and poll_id != association.provider_poll_id:
                return True
        elif row.provider_poll_association_id is not None:
            if poll_id == association.provider_poll_id:
                return True
            continue
        elif isinstance(poll_id, str) and poll_id:
            if poll_id != association.provider_poll_id:
                continue
        elif history_rows:
            if len(history_rows) != 1:
                return True
            history = history_rows[0]
            if history.provider_poll_association_id != association.id:
                continue
        elif (
            row.status == "rejected"
            and row.last_error_code in DEFINITIVE_POLL_REJECTIONS
        ):
            continue

        if history_rows:
            if len(history_rows) != 1:
                return True
            history = history_rows[0]
            if history.provider_poll_association_id != association.id:
                return True
            if history.challenge_id != challenge.id:
                return True
            if history.student_id != student_id:
                continue
            expected_error = (
                "poll_response_accepted"
                if history.acceptance_disposition == "applied_current"
                else "poll_response_stale"
            )
            if (
                row.status != "processed"
                or row.last_error_code != expected_error
                or history.received_at != row.received_at
                or history.sequence_epoch != row.sequence_epoch
                or history.provider_sequence != row.provider_sequence
            ):
                return True
            continue

        if (
            row.status == "rejected"
            and row.last_error_code in DEFINITIVE_POLL_REJECTIONS
        ):
            continue
        provider_user_id = (
            payload.get("provider_user_id") if isinstance(payload, dict) else None
        )
        if not isinstance(provider_user_id, str):
            return True
        valid_for_student = provider_user_id in provider_user_ids and any(
            identity.provider_user_id == provider_user_id
            and identity.verified_at < row.received_at
            and (identity.revoked_at is None or row.received_at < identity.revoked_at)
            for identity in identities
        )
        pending_proof_for_student = provider_user_id in proof_user_ids and any(
            isinstance(proof.normalized_payload, dict)
            and proof.normalized_payload.get("provider_user_id") == provider_user_id
            and proof.received_at < row.received_at
            for proof in pending_proofs
        )
        if not (valid_for_student or pending_proof_for_student):
            continue
        if row.status in {"pending", "processing", "quarantined"}:
            return True
        if (
            row.status == "rejected"
            and row.last_error_code not in DEFINITIVE_POLL_REJECTIONS
        ):
            return True
        if row.status == "processed":
            return True
    return False
