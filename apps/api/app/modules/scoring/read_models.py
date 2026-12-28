"""Consistent, read-only group leaderboard and student progress queries."""

from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import and_, exists, false, func, or_, select, true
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

_BADGE_CODES = ("daily_star", "maths_explorer")


def get_group_leaderboard(
    session: Session, current: ActiveUserProfile, group_id: UUID
) -> GroupLeaderboardResponse:
    """Return a complete leaderboard from one PostgreSQL statement snapshot."""
    try:
        settlements, control = _read_context(current, group_id)
        totals = (
            select(
                PointTransaction.student_id.label("student_id"),
                func.sum(PointTransaction.points).label("total_points"),
            )
            .select_from(PointTransaction)
            .join(
                settlements,
                settlements.c.settlement_id == PointTransaction.settlement_id,
            )
            .group_by(PointTransaction.student_id)
            .cte("student_totals")
        )
        latest_snapshot = _latest_snapshot_query(settlements).cte("latest_snapshot")
        badges = _badge_counts_query(group_id, current).cte("badge_counts")
        rank = func.rank().over(order_by=totals.c.total_points.desc()).label("rank")
        ranked = (
            select(
                totals.c.student_id,
                latest_snapshot.c.display_name,
                totals.c.total_points,
                rank,
                func.coalesce(badges.c.daily_star, 0).label("daily_star"),
                func.coalesce(badges.c.maths_explorer, 0).label("maths_explorer"),
            )
            .select_from(totals)
            .join(latest_snapshot, latest_snapshot.c.student_id == totals.c.student_id)
            .outerjoin(badges, badges.c.student_id == totals.c.student_id)
            .cte("ranked_students")
        )
        rows = session.execute(
            select(
                control.c.authorized,
                control.c.integrity_ok,
                control.c.as_of,
                ranked.c.student_id,
                ranked.c.display_name,
                ranked.c.total_points,
                ranked.c.rank,
                ranked.c.daily_star,
                ranked.c.maths_explorer,
            )
            .select_from(control.outerjoin(ranked, true()))
            .order_by(
                ranked.c.rank,
                func.lower(ranked.c.display_name),
                ranked.c.student_id,
            )
        ).all()
        first = rows[0]
        _validate_read_control(first.authorized, first.integrity_ok)
        return GroupLeaderboardResponse(
            learning_group_id=group_id,
            as_of=first.as_of,
            entries=[
                LeaderboardEntryResponse(
                    student_id=row.student_id,
                    display_name=row.display_name,
                    total_points=row.total_points,
                    rank=row.rank,
                    badge_counts=BadgeCounts(
                        daily_star=row.daily_star,
                        maths_explorer=row.maths_explorer,
                    ),
                )
                for row in rows
                if row.student_id is not None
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
    """Return one student's aggregates from a single statement snapshot."""
    try:
        settlements, control = _read_context(current, group_id)
        aggregate = (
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
            .select_from(PointTransaction)
            .join(
                settlements,
                settlements.c.settlement_id == PointTransaction.settlement_id,
            )
            .where(PointTransaction.student_id == student_id)
            .cte("student_progress")
        )
        latest_snapshot = _latest_snapshot_query(
            settlements, student_id=student_id
        ).cte("latest_student_snapshot")
        badges = _badge_counts_query(group_id, current, student_id=student_id).cte(
            "student_badge_counts"
        )
        row = session.execute(
            select(
                control.c.authorized,
                control.c.integrity_ok,
                aggregate.c.settled_count,
                aggregate.c.correct_count,
                aggregate.c.incorrect_count,
                aggregate.c.retracted_count,
                aggregate.c.no_response_count,
                aggregate.c.total_points,
                latest_snapshot.c.display_name,
                func.coalesce(badges.c.daily_star, 0).label("daily_star"),
                func.coalesce(badges.c.maths_explorer, 0).label("maths_explorer"),
            ).select_from(
                control.outerjoin(aggregate, true())
                .outerjoin(latest_snapshot, true())
                .outerjoin(badges, true())
            )
        ).one()
        _validate_read_control(row.authorized, row.integrity_ok)
        if row.settled_count == 0 or row.display_name is None:
            raise _progress_not_found()
        answered_count = row.correct_count + row.incorrect_count
        return StudentProgressResponse(
            learning_group_id=group_id,
            student_id=student_id,
            display_name=row.display_name,
            settled_challenges_count=row.settled_count,
            answered_count=answered_count,
            correct_count=row.correct_count,
            incorrect_count=row.incorrect_count,
            retracted_count=row.retracted_count,
            no_response_count=row.no_response_count,
            unanswered_count=row.retracted_count + row.no_response_count,
            answer_rate=_percentage(answered_count, row.settled_count),
            correctness_rate=_percentage(row.correct_count, answered_count),
            total_points=row.total_points,
            badge_counts=BadgeCounts(
                daily_star=row.daily_star,
                maths_explorer=row.maths_explorer,
            ),
        )
    except HTTPException:
        raise
    except SQLAlchemyError:
        raise _unavailable() from None


def _read_context(current: ActiveUserProfile, group_id: UUID):
    """Build CTEs that authorize and validate all group evidence in one query."""
    if ApplicationRole.ADMIN in current.roles:
        access_predicate = LearningGroup.id == group_id
    elif ApplicationRole.TEACHER in current.roles:
        access_predicate = and_(
            LearningGroup.id == group_id,
            LearningGroup.owner_user_profile_id == current.profile.id,
        )
    else:
        access_predicate = false()
    authorized_group = (
        select(LearningGroup.id.label("group_id"))
        .where(access_predicate)
        .cte("authorized_group")
    )
    settlements = (
        select(
            ChallengeScoreSettlement.id.label("settlement_id"),
            ChallengeScoreSettlement.challenge_id.label("challenge_id"),
            ChallengeScoreSettlement.participant_count.label("participant_count"),
        )
        .select_from(ChallengeScoreSettlement)
        .join(Challenge, Challenge.id == ChallengeScoreSettlement.challenge_id)
        .join(
            authorized_group, authorized_group.c.group_id == Challenge.learning_group_id
        )
        .cte("group_settlements")
    )
    ledger_counts = (
        select(
            settlements.c.settlement_id,
            func.count(PointTransaction.id).label("ledger_count"),
        )
        .select_from(settlements)
        .outerjoin(
            PointTransaction,
            PointTransaction.settlement_id == settlements.c.settlement_id,
        )
        .group_by(settlements.c.settlement_id)
        .cte("settlement_ledger_counts")
    )
    snapshot_counts = (
        select(
            ChallengeParticipant.challenge_id.label("challenge_id"),
            func.count(ChallengeParticipant.student_id).label("snapshot_count"),
        )
        .select_from(ChallengeParticipant)
        .join(
            settlements,
            settlements.c.challenge_id == ChallengeParticipant.challenge_id,
        )
        .group_by(ChallengeParticipant.challenge_id)
        .cte("settlement_snapshot_counts")
    )
    mismatched_settlements = (
        select(settlements.c.settlement_id)
        .select_from(settlements)
        .outerjoin(
            ledger_counts,
            ledger_counts.c.settlement_id == settlements.c.settlement_id,
        )
        .outerjoin(
            snapshot_counts,
            snapshot_counts.c.challenge_id == settlements.c.challenge_id,
        )
        .where(
            or_(
                func.coalesce(ledger_counts.c.ledger_count, 0)
                != settlements.c.participant_count,
                func.coalesce(snapshot_counts.c.snapshot_count, 0)
                != settlements.c.participant_count,
            )
        )
        .cte("mismatched_settlements")
    )
    control = select(
        exists(select(1).select_from(authorized_group)).label("authorized"),
        ~exists(select(1).select_from(mismatched_settlements)).label("integrity_ok"),
        func.statement_timestamp().label("as_of"),
    ).cte("read_control")
    return settlements, control


def _latest_snapshot_query(settlements, *, student_id: UUID | None = None):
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
        .select_from(ChallengeParticipant)
        .join(Challenge, Challenge.id == ChallengeParticipant.challenge_id)
        .join(settlements, settlements.c.challenge_id == Challenge.id)
    )
    if student_id is not None:
        statement = statement.where(ChallengeParticipant.student_id == student_id)
    ranked = statement.subquery("ranked_snapshots")
    return select(ranked.c.student_id, ranked.c.display_name).where(
        ranked.c.snapshot_rank == 1
    )


def _badge_counts_query(
    group_id: UUID, current: ActiveUserProfile, *, student_id: UUID | None = None
):
    authorized_group = (
        select(LearningGroup.id.label("group_id"))
        .where(_group_access_predicate(current, group_id))
        .cte("badge_authorized_group")
    )
    statement = (
        select(
            StudentBadge.student_id.label("student_id"),
            func.count(StudentBadge.id)
            .filter(StudentBadge.badge_code == "daily_star")
            .label("daily_star"),
            func.count(StudentBadge.id)
            .filter(StudentBadge.badge_code == "maths_explorer")
            .label("maths_explorer"),
        )
        .select_from(StudentBadge)
        .join(
            authorized_group,
            authorized_group.c.group_id == StudentBadge.learning_group_id,
        )
        .where(StudentBadge.badge_code.in_(_BADGE_CODES))
    )
    if student_id is not None:
        statement = statement.where(StudentBadge.student_id == student_id)
    return statement.group_by(StudentBadge.student_id)


def _group_access_predicate(current: ActiveUserProfile, group_id: UUID):
    if ApplicationRole.ADMIN in current.roles:
        return LearningGroup.id == group_id
    if ApplicationRole.TEACHER in current.roles:
        return and_(
            LearningGroup.id == group_id,
            LearningGroup.owner_user_profile_id == current.profile.id,
        )
    return false()


def _validate_read_control(authorized: bool, integrity_ok: bool) -> None:
    if not authorized:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group not found.")
    if not integrity_ok:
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
