"""Transactional evaluation of the two approved immutable badge rules."""

from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.groups.models import LearningGroup
from app.modules.scoring.models import (
    Badge,
    ChallengeScoreSettlement,
    PointTransaction,
    StudentBadge,
)

DEFINITION_VERSION = "v1"
CORRECT_POINTS = 10
APPROVED_DEFINITIONS = (
    ("daily_star", "Daily Star", "challenge"),
    ("maths_explorer", "Maths Explorer", "learning_group"),
)


def maths_explorer_eligible(
    challenge_ids: set[UUID], triggering_challenge_id: UUID
) -> bool:
    """Require five distinct correct settled challenges, including this trigger."""
    return len(challenge_ids) >= 5 and triggering_challenge_id in challenge_ids


class BadgeDefinitionMismatch(RuntimeError):
    """An existing immutable definition differs from the approved seed."""


class BadgeEvidenceMismatch(ValueError):
    """A settlement or ledger does not support safe badge evaluation."""


def ensure_badge_definitions(session: Session) -> dict[str, Badge]:
    """Insert missing v1 definitions and fail closed on any exact-definition drift."""
    session.execute(
        insert(Badge)
        .values(
            [
                {
                    "code": code,
                    "definition_version": DEFINITION_VERSION,
                    "display_name": display_name,
                    "award_scope": scope,
                }
                for code, display_name, scope in APPROVED_DEFINITIONS
            ]
        )
        .on_conflict_do_nothing(index_elements=[Badge.code, Badge.definition_version])
    )
    rows = session.scalars(
        select(Badge).where(
            Badge.definition_version == DEFINITION_VERSION,
            Badge.code.in_([code for code, _, _ in APPROVED_DEFINITIONS]),
        )
    ).all()
    definitions = {row.code: row for row in rows}
    for code, display_name, scope in APPROVED_DEFINITIONS:
        row = definitions.get(code)
        if row is None or row.display_name != display_name or row.award_scope != scope:
            raise BadgeDefinitionMismatch("Approved badge definition mismatch")
    return definitions


def evaluate_settlement_badges(
    session: Session, settlement_id: UUID, learning_group_id: UUID
) -> None:
    """Reconcile awards supported only by one locked-group settlement."""
    definitions = ensure_badge_definitions(session)
    settlement = session.scalar(
        select(ChallengeScoreSettlement).where(
            ChallengeScoreSettlement.id == settlement_id
        )
    )
    if settlement is None:
        raise BadgeEvidenceMismatch("Missing triggering settlement")
    challenge = session.scalar(
        select(Challenge).where(Challenge.id == settlement.challenge_id)
    )
    group = session.scalar(
        select(LearningGroup).where(LearningGroup.id == learning_group_id)
    )
    if (
        challenge is None
        or group is None
        or challenge.learning_group_id != learning_group_id
        or challenge.status != "closed"
        or challenge.closed_at is None
        or settlement.policy_version != "scoring-v1"
        or settlement.closes_at_snapshot != challenge.closes_at
        or settlement.closed_at_snapshot != challenge.closed_at
        or settlement.effective_cutoff != min(challenge.closes_at, challenge.closed_at)
        or settlement.participant_count <= 0
    ):
        raise BadgeEvidenceMismatch("Invalid triggering challenge evidence")

    participants = session.scalars(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    ).all()
    participant_ids = set(participants)
    ledger_rows = session.scalars(
        select(PointTransaction)
        .where(PointTransaction.settlement_id == settlement.id)
        .order_by(PointTransaction.student_id)
    ).all()
    if (
        len(participant_ids) != settlement.participant_count
        or len(ledger_rows) != settlement.participant_count
        or {row.student_id for row in ledger_rows} != participant_ids
        or any(row.challenge_id != challenge.id for row in ledger_rows)
        or sum(row.outcome in {"correct", "incorrect"} for row in ledger_rows)
        != settlement.answered_count
        or sum(row.outcome == "correct" for row in ledger_rows)
        != settlement.correct_count
        or any(
            (row.outcome == "correct" and row.points != CORRECT_POINTS)
            or (row.outcome != "correct" and row.points != 0)
            for row in ledger_rows
        )
    ):
        raise BadgeEvidenceMismatch("Invalid triggering participant ledger")

    for ledger in ledger_rows:
        if ledger.outcome != "correct" or ledger.points != CORRECT_POINTS:
            continue
        if (
            session.scalar(
                select(StudentBadge.id).where(
                    StudentBadge.badge_code == "daily_star",
                    StudentBadge.award_scope == "challenge",
                    StudentBadge.student_id == ledger.student_id,
                    StudentBadge.challenge_id == challenge.id,
                )
            )
            is None
        ):
            session.add(
                StudentBadge(
                    badge_id=definitions["daily_star"].id,
                    badge_code="daily_star",
                    award_scope="challenge",
                    student_id=ledger.student_id,
                    learning_group_id=learning_group_id,
                    challenge_id=challenge.id,
                    triggering_settlement_id=settlement.id,
                )
            )

        qualifying_challenges = set(
            session.scalars(
                select(PointTransaction.challenge_id)
                .join(
                    ChallengeScoreSettlement,
                    and_(
                        ChallengeScoreSettlement.id == PointTransaction.settlement_id,
                        ChallengeScoreSettlement.challenge_id
                        == PointTransaction.challenge_id,
                    ),
                )
                .join(Challenge, Challenge.id == PointTransaction.challenge_id)
                .join(
                    ChallengeParticipant,
                    and_(
                        ChallengeParticipant.challenge_id
                        == PointTransaction.challenge_id,
                        ChallengeParticipant.student_id == PointTransaction.student_id,
                    ),
                )
                .where(
                    PointTransaction.student_id == ledger.student_id,
                    PointTransaction.outcome == "correct",
                    PointTransaction.points == CORRECT_POINTS,
                    Challenge.learning_group_id == learning_group_id,
                    Challenge.status == "closed",
                )
                .distinct()
            ).all()
        )
        if challenge.id not in qualifying_challenges:
            raise BadgeEvidenceMismatch("Triggering settlement is not qualifying")
        if (
            maths_explorer_eligible(qualifying_challenges, challenge.id)
            and session.scalar(
                select(StudentBadge.id).where(
                    StudentBadge.badge_code == "maths_explorer",
                    StudentBadge.award_scope == "learning_group",
                    StudentBadge.student_id == ledger.student_id,
                    StudentBadge.learning_group_id == learning_group_id,
                )
            )
            is None
        ):
            session.add(
                StudentBadge(
                    badge_id=definitions["maths_explorer"].id,
                    badge_code="maths_explorer",
                    award_scope="learning_group",
                    student_id=ledger.student_id,
                    learning_group_id=learning_group_id,
                    challenge_id=None,
                    triggering_settlement_id=settlement.id,
                )
            )
    session.flush()
