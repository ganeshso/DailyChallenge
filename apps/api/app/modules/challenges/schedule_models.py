"""Persistence for explicitly approved challenge publication schedules."""

from datetime import datetime, time
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Time,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ChallengePublicationSchedule(Base):
    """One auditable, versioned publication schedule per challenge."""

    __tablename__ = "challenge_publication_schedules"
    __table_args__ = (
        CheckConstraint(
            "status IN ('scheduled', 'needs_reapproval', 'paused', 'cancelled', "
            "'published', 'expired')",
            name="ck_challenge_publication_schedules_status",
        ),
        CheckConstraint(
            "btrim(time_zone) <> ''", name="ck_challenge_publication_schedules_zone"
        ),
        CheckConstraint(
            "missed_publication_grace_minutes BETWEEN 0 AND 1440",
            name="ck_challenge_publication_schedules_grace",
        ),
        CheckConstraint(
            "version > 0 AND approved_version > 0 AND approved_version <= version",
            name="ck_challenge_publication_schedules_version",
        ),
        CheckConstraint(
            "jsonb_typeof(approved_resource_snapshot) = 'object'",
            name="ck_challenge_publication_schedules_snapshot",
        ),
        CheckConstraint(
            "(automation_authorized_by_user_profile_id IS NULL AND "
            "automation_authorized_at IS NULL AND "
            "automation_authorized_version IS NULL AND "
            "automation_revoked_at IS NULL) OR "
            "(automation_authorized_by_user_profile_id IS NOT NULL AND "
            "automation_authorized_at IS NOT NULL AND "
            "automation_authorized_version IS NOT NULL AND "
            "automation_authorized_version > 0 AND "
            "automation_authorized_version <= version)",
            name="ck_challenge_publication_schedules_grant_provenance",
        ),
        Index(
            "ix_challenge_publication_schedules_due",
            "status",
            "last_checked_at",
            "scheduled_for",
            "challenge_id",
        ),
    )

    challenge_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "challenges.id",
            name="fk_challenge_publication_schedules_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        primary_key=True,
    )
    scheduled_for: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    local_publication_time: Mapped[time] = mapped_column(Time(), nullable=False)
    time_zone: Mapped[str] = mapped_column(String(128), nullable=False)
    missed_publication_grace_minutes: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("15")
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default=text("'scheduled'")
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )
    approved_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )
    approved_resource_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False
    )
    approved_by_user_profile_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_challenge_publication_schedules_approver",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    automation_authorized_by_user_profile_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_challenge_publication_schedules_grantor",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        )
    )
    automation_authorized_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    automation_authorized_version: Mapped[int | None] = mapped_column(Integer)
    automation_revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        server_onupdate=FetchedValue(),
    )


class ChallengeScheduleAuthorizationEvent(Base):
    """Append-only human evidence for automation grants and their revocation."""

    __tablename__ = "challenge_schedule_authorization_events"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_challenge_schedule_authorization_events"),
        CheckConstraint(
            "action IN ('schedule_approved', 'automation_authorized', "
            "'automation_revoked')",
            name="ck_challenge_schedule_authorization_events_action",
        ),
        CheckConstraint(
            "schedule_version > 0",
            name="ck_challenge_schedule_authorization_events_version",
        ),
        CheckConstraint(
            "action <> 'schedule_approved' OR "
            "jsonb_typeof(approved_resource_snapshot) = 'object'",
            name="ck_challenge_schedule_authorization_events_snapshot",
        ),
        Index(
            "ix_challenge_schedule_authorization_events_challenge",
            "challenge_id",
            "occurred_at",
            "id",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    challenge_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "challenge_publication_schedules.challenge_id",
            name="fk_challenge_schedule_authorization_events_schedule",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    schedule_version: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_user_profile_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_challenge_schedule_authorization_events_actor",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    approved_resource_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
