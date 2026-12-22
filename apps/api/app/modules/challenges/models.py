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
            "((status IN ('draft', 'cancelled') AND published_at IS NULL "
            "AND closed_at IS NULL) OR "
            "(status = 'published' AND published_at IS NOT NULL "
            "AND closed_at IS NULL) OR "
            "(status = 'closed' AND published_at IS NOT NULL "
            "AND closed_at IS NOT NULL)) AND "
            "(published_at IS NULL OR closes_at > published_at) AND "
            "(closed_at IS NULL OR closed_at >= published_at)",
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
