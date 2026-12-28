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


class Badge(Base):
    """Immutable versioned definition for an approved achievement badge."""

    __tablename__ = "badges"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_badges"),
        UniqueConstraint("code", "definition_version", name="uq_badges_code_version"),
        UniqueConstraint("id", "code", "award_scope", name="uq_badges_id_code_scope"),
        CheckConstraint(
            "code IN ('daily_star', 'maths_explorer') AND "
            "award_scope IN ('challenge', 'learning_group') AND "
            "((code = 'daily_star' AND award_scope = 'challenge') OR "
            "(code = 'maths_explorer' AND award_scope = 'learning_group'))",
            name="ck_badges_code_scope",
        ),
        CheckConstraint(
            "length(btrim(definition_version)) > 0",
            name="ck_badges_definition_version_nonblank",
        ),
        CheckConstraint(
            "length(btrim(display_name)) > 0", name="ck_badges_display_name_nonblank"
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    code: Mapped[str] = mapped_column(Text, nullable=False)
    definition_version: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    award_scope: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


class StudentBadge(Base):
    """Immutable award evidence tied to one settled participant outcome."""

    __tablename__ = "student_badges"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_student_badges"),
        CheckConstraint(
            "((badge_code = 'daily_star' AND award_scope = 'challenge' "
            "AND challenge_id IS NOT NULL) OR "
            "(badge_code = 'maths_explorer' AND award_scope = 'learning_group' "
            "AND challenge_id IS NULL))",
            name="ck_student_badges_scope_shape",
        ),
        ForeignKeyConstraint(
            ["badge_id", "badge_code", "award_scope"],
            ["badges.id", "badges.code", "badges.award_scope"],
            name="fk_student_badges_definition_code_scope",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["student_id"],
            ["students.id"],
            name="fk_student_badges_student",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["learning_group_id"],
            ["learning_groups.id"],
            name="fk_student_badges_group",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "challenge_participants.challenge_id",
                "challenge_participants.student_id",
            ],
            name="fk_student_badges_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["triggering_settlement_id"],
            ["challenge_score_settlements.id"],
            name="fk_student_badges_settlement",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["triggering_settlement_id", "challenge_id"],
            [
                "challenge_score_settlements.id",
                "challenge_score_settlements.challenge_id",
            ],
            name="fk_student_badges_challenge_settlement",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        Index(
            "uq_student_badges_challenge_award",
            "badge_code",
            "student_id",
            "challenge_id",
            unique=True,
            postgresql_where=text("award_scope = 'challenge'"),
        ),
        Index(
            "uq_student_badges_group_award",
            "badge_code",
            "student_id",
            "learning_group_id",
            unique=True,
            postgresql_where=text("award_scope = 'learning_group'"),
        ),
        Index(
            "ix_student_badges_student_group_awarded",
            "student_id",
            "learning_group_id",
            "awarded_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    badge_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    badge_code: Mapped[str] = mapped_column(Text, nullable=False)
    award_scope: Mapped[str] = mapped_column(Text, nullable=False)
    student_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    learning_group_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    challenge_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    triggering_settlement_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    awarded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
