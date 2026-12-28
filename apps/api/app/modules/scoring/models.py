"""Immutable persistence models for challenge settlements and point evidence."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ChallengeScoreSettlement(Base):
    """Immutable scoring policy and outcome-count snapshot for one challenge."""

    __tablename__ = "challenge_score_settlements"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_challenge_score_settlements"),
        UniqueConstraint(
            "challenge_id", name="uq_challenge_score_settlements_challenge"
        ),
        UniqueConstraint(
            "id",
            "challenge_id",
            name="uq_challenge_score_settlements_id_challenge",
        ),
        CheckConstraint(
            "length(btrim(policy_version)) > 0",
            name="ck_challenge_score_settlements_policy",
        ),
        CheckConstraint(
            "effective_cutoff = LEAST(closes_at_snapshot, closed_at_snapshot)",
            name="ck_challenge_score_settlements_cutoff",
        ),
        CheckConstraint(
            "participant_count > 0 AND answered_count >= 0 AND correct_count >= 0 "
            "AND correct_count <= answered_count "
            "AND answered_count <= participant_count",
            name="ck_challenge_score_settlements_counts",
        ),
        ForeignKeyConstraint(
            ["challenge_id"],
            ["challenges.id"],
            name="fk_challenge_score_settlements_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["provider_poll_association_id"],
            ["provider_poll_associations.id"],
            name="fk_challenge_score_settlements_poll_association",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["settled_by_user_profile_id"],
            ["user_profiles.id"],
            name="fk_challenge_score_settlements_actor",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        Index(
            "ix_challenge_score_settlements_poll_association",
            "provider_poll_association_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    challenge_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    provider_poll_association_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    policy_version: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'scoring-v1'")
    )
    closes_at_snapshot: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    closed_at_snapshot: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    effective_cutoff: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    participant_count: Mapped[int] = mapped_column(Integer, nullable=False)
    answered_count: Mapped[int] = mapped_column(Integer, nullable=False)
    correct_count: Mapped[int] = mapped_column(Integer, nullable=False)
    settled_by_user_profile_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    settled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


class PointTransaction(Base):
    """One immutable per-participant scoring outcome, including zero points."""

    __tablename__ = "point_transactions"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_point_transactions"),
        UniqueConstraint(
            "settlement_id",
            "student_id",
            name="uq_point_transactions_settlement_student",
        ),
        CheckConstraint(
            "outcome IN ('correct', 'incorrect', 'retracted', 'unanswered')",
            name="ck_point_transactions_outcome",
        ),
        CheckConstraint("points >= 0", name="ck_point_transactions_points"),
        CheckConstraint(
            "((outcome IN ('correct', 'incorrect', 'retracted') AND "
            "final_response_id IS NOT NULL AND final_response_history_id IS NOT NULL) "
            "OR (outcome = 'unanswered' AND final_response_id IS NULL "
            "AND final_response_history_id IS NULL))",
            name="ck_point_transactions_outcome_evidence",
        ),
        ForeignKeyConstraint(
            ["settlement_id", "challenge_id"],
            [
                "challenge_score_settlements.id",
                "challenge_score_settlements.challenge_id",
            ],
            name="fk_point_transactions_settlement_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "challenge_participants.challenge_id",
                "challenge_participants.student_id",
            ],
            name="fk_point_transactions_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["final_response_id", "challenge_id", "student_id"],
            [
                "challenge_responses.id",
                "challenge_responses.challenge_id",
                "challenge_responses.student_id",
            ],
            name="fk_point_transactions_final_response",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["final_response_history_id"],
            ["challenge_response_history.id"],
            name="fk_point_transactions_final_history",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        Index(
            "ix_point_transactions_student_settlement", "student_id", "settlement_id"
        ),
        Index("ix_point_transactions_challenge_student", "challenge_id", "student_id"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    settlement_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    challenge_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    student_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    final_response_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    final_response_history_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    points: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
