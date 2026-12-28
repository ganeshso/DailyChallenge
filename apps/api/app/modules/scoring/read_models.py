"""Read-only, group-scoped leaderboard and student progress queries."""

from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.groups.models import LearningGroup
from app.modules.scoring.models import (
    ChallengeScoreSettlement,
    PointTransaction,
    StudentBadge,
)
from app.modules.scoring.read_schemas import (
    BadgeCounts,
    GroupLeaderboardResponse,
    LeaderboardEntryResponse,
    StudentProgressResponse,
)
from app.modules.users.models import ApplicationRole
from app.modules.users.services import ActiveUserProfile


def get_group_leaderboard(
    session: Session, current: ActiveUserProfile, group_id: UUID
) -> GroupLeaderboardResponse:
    """Return every eligible historical participant, ranked by settled points."""
    try:
        _require_group_access(session, current, group_id)
        _ensure_complete_ledgers(session, group_id)

        totals = (
            select(
                PointTransaction.student_id.label("student_id"),
                func.sum(PointTransaction.points).label("total_points"),
            )
            .join(
                ChallengeScoreSettlement,
                ChallengeScoreSettlement.id == PointTransaction.settlement_id,
            )
            .join(Challenge, Challenge.id == PointTransaction.challenge_id)
            .where(Challenge.learning_group_id == group_id)
            .group_by(PointTransaction.student_id)
            .subquery("student_totals")
        )
        latest_snapshot = _latest_snapshot_query(group_id).subquery("latest_snapshot")
        badges = _badge_counts_query(group_id).subquery("badge_counts")
        rank = func.rank().over(order_by=totals.c.total_points.desc()).label("rank")
        rows = session.execute(
            select(
                totals.c.student_id,
                latest_snapshot.c.display_name,
                totals.c.total_points,
                rank,
                func.coalesce(badges.c.daily_star, 0).label("daily_star"),
                func.coalesce(badges.c.maths_explorer, 0).label("maths_explorer"),
            )
            .join(
                latest_snapshot,
                latest_snapshot.c.student_id == totals.c.student_id,
            )
            .outerjoin(badges, badges.c.student_id == totals.c.student_id)
            .order_by(
                rank,
                func.lower(latest_snapshot.c.display_name),
                totals.c.student_id,
            )
        ).all()
        as_of = session.scalar(select(func.clock_timestamp()))
        return GroupLeaderboardResponse(
            learning_group_id=group_id,
            as_of=as_of,
            entries=[
                LeaderboardEntryResponse(
                    student_id=row.student_id,
                    display_name=row.display_name,
                    total_points=row.total_points,
                    rank=row._mapping["rank"],
                    badge_counts=BadgeCounts(
                        daily_star=row.daily_star,
                        maths_explorer=row.maths_explorer,
                    ),
                )
                for row in rows
            ],
        )
    except HTTPException:
        raise
    except SQLAlchemyError:
        raise _unavailable() from None


def get_student_progress(
    session: Session,
    current: ActiveUserProfile,
    group_id: UUID,
    student_id: UUID,
) -> StudentProgressResponse:
    """Return settled ledger aggregates for a historical group participant."""
    try:
        _require_group_access(session, current, group_id)
        _ensure_complete_ledgers(session, group_id)
        aggregate = session.execute(
            select(
                func.count(PointTransaction.id).label("settled_count"),
                func.count(PointTransaction.id)
                .filter(PointTransaction.outcome == "correct")
                .label("correct_count"),
                func.count(PointTransaction.id)
                .filter(PointTransaction.outcome == "incorrect")
                .label("incorrect_count"),
                func.count(PointTransaction.id)
                .filter(PointTransaction.outcome == "retracted")
                .label("retracted_count"),
                func.count(PointTransaction.id)
                .filter(PointTransaction.outcome == "unanswered")
                .label("no_response_count"),
                func.coalesce(func.sum(PointTransaction.points), 0).label(
                    "total_points"
                ),
            )
            .join(
                ChallengeScoreSettlement,
                ChallengeScoreSettlement.id == PointTransaction.settlement_id,
            )
            .join(Challenge, Challenge.id == PointTransaction.challenge_id)
            .where(
                Challenge.learning_group_id == group_id,
                PointTransaction.student_id == student_id,
            )
        ).one()
        if aggregate.settled_count == 0:
            raise _progress_not_found()

        latest_snapshot = _latest_snapshot_query(
            group_id, student_id=student_id
        ).subquery("latest_student_snapshot")
        display_name = session.scalar(select(latest_snapshot.c.display_name).limit(1))
        if display_name is None:
            raise _progress_not_found()

        badge_counts = session.execute(
            _badge_counts_query(group_id, student_id=student_id)
        ).one_or_none()
        correct_count = aggregate.correct_count
        incorrect_count = aggregate.incorrect_count
        answered_count = correct_count + incorrect_count
        retracted_count = aggregate.retracted_count
        no_response_count = aggregate.no_response_count
        return StudentProgressResponse(
            learning_group_id=group_id,
            student_id=student_id,
            display_name=display_name,
            settled_challenges_count=aggregate.settled_count,
            answered_count=answered_count,
            correct_count=correct_count,
            incorrect_count=incorrect_count,
            retracted_count=retracted_count,
            no_response_count=no_response_count,
            unanswered_count=retracted_count + no_response_count,
            answer_rate=_percentage(answered_count, aggregate.settled_count),
            correctness_rate=_percentage(correct_count, answered_count),
            total_points=aggregate.total_points,
            badge_counts=BadgeCounts(
                daily_star=badge_counts.daily_star if badge_counts else 0,
                maths_explorer=badge_counts.maths_explorer if badge_counts else 0,
            ),
        )
    except HTTPException:
        raise
    except SQLAlchemyError:
        raise _unavailable() from None


def _latest_snapshot_query(group_id: UUID, *, student_id: UUID | None = None):
    """Select latest settled participant snapshots without current roster joins."""
    row_number = (
        func.row_number()
        .over(
            partition_by=ChallengeParticipant.student_id,
            order_by=(
                ChallengeParticipant.snapshot_at.desc(),
                Challenge.challenge_date.desc(),
                ChallengeParticipant.challenge_id.desc(),
            ),
        )
        .label("snapshot_rank")
    )
    statement = (
        select(
            ChallengeParticipant.student_id.label("student_id"),
            ChallengeParticipant.display_name_snapshot.label("display_name"),
            row_number,
        )
        .join(Challenge, Challenge.id == ChallengeParticipant.challenge_id)
        .join(
            ChallengeScoreSettlement,
            ChallengeScoreSettlement.challenge_id == Challenge.id,
        )
        .where(Challenge.learning_group_id == group_id)
    )
    if student_id is not None:
        statement = statement.where(ChallengeParticipant.student_id == student_id)
    ranked = statement.subquery("ranked_snapshots")
    return select(ranked.c.student_id, ranked.c.display_name).where(
        ranked.c.snapshot_rank == 1
    )


def _badge_counts_query(group_id: UUID, *, student_id: UUID | None = None):
    statement = select(
        StudentBadge.student_id.label("student_id"),
        func.count(StudentBadge.id)
        .filter(StudentBadge.badge_code == "daily_star")
        .label("daily_star"),
        func.count(StudentBadge.id)
        .filter(StudentBadge.badge_code == "maths_explorer")
        .label("maths_explorer"),
    ).where(
        StudentBadge.learning_group_id == group_id,
        StudentBadge.badge_code.in_(_BADGE_CODES),
    )
    if student_id is not None:
        statement = statement.where(StudentBadge.student_id == student_id)
    return statement.group_by(StudentBadge.student_id)


_BADGE_CODES = ("daily_star", "maths_explorer")


def _require_group_access(
    session: Session, current: ActiveUserProfile, group_id: UUID
) -> LearningGroup:
    group = session.scalar(select(LearningGroup).where(LearningGroup.id == group_id))
    if group is None or (
        ApplicationRole.ADMIN not in current.roles
        and (
            ApplicationRole.TEACHER not in current.roles
            or group.owner_user_profile_id != current.profile.id
        )
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found.")
    return group


def _ensure_complete_ledgers(session: Session, group_id: UUID) -> None:
    ledger_counts = session.execute(
        select(
            ChallengeScoreSettlement.id,
            ChallengeScoreSettlement.participant_count,
            func.count(PointTransaction.id),
        )
        .join(
            Challenge,
            Challenge.id == ChallengeScoreSettlement.challenge_id,
        )
        .outerjoin(
            PointTransaction,
            PointTransaction.settlement_id == ChallengeScoreSettlement.id,
        )
        .where(Challenge.learning_group_id == group_id)
        .group_by(
            ChallengeScoreSettlement.id,
            ChallengeScoreSettlement.participant_count,
        )
    ).all()
    snapshot_counts = dict(
        session.execute(
            select(
                ChallengeScoreSettlement.id,
                func.count(ChallengeParticipant.student_id),
            )
            .join(
                Challenge,
                Challenge.id == ChallengeScoreSettlement.challenge_id,
            )
            .outerjoin(
                ChallengeParticipant,
                ChallengeParticipant.challenge_id == Challenge.id,
            )
            .where(Challenge.learning_group_id == group_id)
            .group_by(ChallengeScoreSettlement.id)
        ).all()
    )
    if any(
        expected != ledger_count or expected != snapshot_counts.get(settlement_id)
        for settlement_id, expected, ledger_count in ledger_counts
    ):
        raise _unavailable()


def _percentage(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    value = Decimal(numerator * 100) / Decimal(denominator)
    return float(value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _progress_not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Student progress not found.")


def _unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE, "Database is unavailable."
    )
