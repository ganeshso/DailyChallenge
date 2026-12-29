"""Persistence model for daily challenges."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    FetchedValue,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Challenge(Base):
    """One group's challenge for a declared local calendar date."""

    __tablename__ = "challenges"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_challenges"),
        UniqueConstraint(
            "learning_group_id", "challenge_date", name="uq_challenges_group_date"
        ),
        CheckConstraint(
            "status IN ('draft', 'published', 'closed', 'cancelled')",
            name="ck_challenges_status",
        ),
        CheckConstraint(
            "btrim(time_zone) <> ''", name="ck_challenges_timezone_nonblank"
        ),
        CheckConstraint(
            "lifecycle_policy_version IN ('legacy-current-v1', 'participation-v1')",
            name="ck_challenges_lifecycle_policy_version",
        ),
        CheckConstraint(
            "(lifecycle_policy_version = 'legacy-current-v1' AND "
            "poll_duration_minutes IS NULL AND answer_revision_minutes IS NULL AND "
            "participation_threshold_percent IS NULL AND "
            "participation_evaluation_delay_minutes IS NULL AND "
            "private_explanation_delay_minutes IS NULL AND "
            "early_completion_threshold_percent IS NULL) OR "
            "(lifecycle_policy_version = 'participation-v1' AND "
            "poll_duration_minutes IS NOT NULL AND "
            "poll_duration_minutes BETWEEN 1 AND 600 AND "
            "answer_revision_minutes IS NOT NULL AND "
            "answer_revision_minutes BETWEEN 1 AND 60 AND "
            "participation_threshold_percent IS NOT NULL AND "
            "participation_threshold_percent BETWEEN 1 AND 100 AND "
            "participation_evaluation_delay_minutes IS NOT NULL AND "
            "participation_evaluation_delay_minutes BETWEEN 1 AND 600 AND "
            "private_explanation_delay_minutes IS NOT NULL AND "
            "private_explanation_delay_minutes BETWEEN 1 AND 600 AND "
            "early_completion_threshold_percent IS NOT NULL AND "
            "early_completion_threshold_percent BETWEEN 1 AND 100)",
            name="ck_challenges_lifecycle_settings",
        ),
        CheckConstraint(
            "(eligible_participant_count IS NULL AND "
            "participation_required_count IS NULL AND "
            "early_completion_required_count IS NULL) OR "
            "(eligible_participant_count IS NOT NULL AND "
            "eligible_participant_count > 0 AND "
            "participation_required_count IS NOT NULL AND "
            "participation_required_count BETWEEN 1 AND eligible_participant_count AND "
            "early_completion_required_count IS NOT NULL AND "
            "early_completion_required_count BETWEEN 1 AND eligible_participant_count)",
            name="ck_challenges_participation_counts",
        ),
        CheckConstraint(
            "lifecycle_policy_version = 'legacy-current-v1' OR "
            "(status IN ('draft', 'cancelled') AND eligible_participant_count IS NULL "
            "AND participation_required_count IS NULL AND "
            "early_completion_required_count IS NULL) OR "
            "(status IN ('published', 'closed') AND "
            "eligible_participant_count IS NOT NULL "
            "AND participation_required_count IS NOT NULL AND "
            "early_completion_required_count IS NOT NULL)",
            name="ck_challenges_lifecycle_policy_snapshot",
        ),
        CheckConstraint(
            "((status IN ('draft', 'cancelled') AND published_at IS NULL "
            "AND closed_at IS NULL) OR "
            "(status = 'published' AND published_at IS NOT NULL "
            "AND closed_at IS NULL) OR "
            "(status = 'closed' AND published_at IS NOT NULL "
            "AND closed_at IS NOT NULL)) AND "
            "(published_at IS NULL OR closes_at > published_at) AND "
            "(closed_at IS NULL OR closed_at >= published_at) AND "
            "(lifecycle_policy_version <> 'participation-v1' OR "
            "status IN ('draft', 'cancelled') OR "
            "closes_at = published_at + "
            "(poll_duration_minutes * interval '1 minute'))",
            name="ck_challenges_lifecycle_timestamps",
        ),
        Index("ix_challenges_status_closes_at", "status", "closes_at"),
        Index("ix_challenges_question_id", "question_id"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    learning_group_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "learning_groups.id",
            name="fk_challenges_group",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    question_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "questions.id",
            name="fk_challenges_question",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    created_by_user_profile_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_challenges_creator",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    challenge_date: Mapped[date] = mapped_column(Date, nullable=False)
    time_zone: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'draft'")
    )
    lifecycle_policy_version: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="legacy-current-v1",
        server_default=text("'legacy-current-v1'"),
    )
    poll_duration_minutes: Mapped[int | None] = mapped_column(SmallInteger)
    answer_revision_minutes: Mapped[int | None] = mapped_column(SmallInteger)
    participation_threshold_percent: Mapped[int | None] = mapped_column(SmallInteger)
    participation_evaluation_delay_minutes: Mapped[int | None] = mapped_column(
        SmallInteger
    )
    private_explanation_delay_minutes: Mapped[int | None] = mapped_column(SmallInteger)
    early_completion_threshold_percent: Mapped[int | None] = mapped_column(SmallInteger)
    eligible_participant_count: Mapped[int | None] = mapped_column(Integer)
    participation_required_count: Mapped[int | None] = mapped_column(Integer)
    early_completion_required_count: Mapped[int | None] = mapped_column(Integer)
    closes_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        server_onupdate=FetchedValue(),
    )


class ChallengeParticipant(Base):
    """Immutable student eligibility details captured for one challenge."""

    __tablename__ = "challenge_participants"
    __table_args__ = (
        PrimaryKeyConstraint(
            "challenge_id", "student_id", name="pk_challenge_participants"
        ),
        CheckConstraint(
            "btrim(display_name_snapshot) <> ''",
            name="ck_challenge_participants_name_nonblank",
        ),
        CheckConstraint(
            "grade_level_snapshot BETWEEN 1 AND 12",
            name="ck_challenge_participants_grade_range",
        ),
        Index(
            "ix_challenge_participants_student_challenge", "student_id", "challenge_id"
        ),
    )

    challenge_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "challenges.id",
            name="fk_challenge_participants_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        primary_key=True,
    )
    student_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "students.id",
            name="fk_challenge_participants_student",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        primary_key=True,
    )
    display_name_snapshot: Mapped[str] = mapped_column(String(120), nullable=False)
    grade_level_snapshot: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    snapshot_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
