"""Persistence models for learning groups and student memberships."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.modules.students.models import Student


class LearningGroup(Base):
    """A named learning group owned by an application profile."""

    __tablename__ = "learning_groups"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_learning_groups"),
        CheckConstraint("btrim(name) <> ''", name="ck_learning_groups_name"),
        CheckConstraint(
            "status IN ('active', 'inactive')", name="ck_learning_groups_status"
        ),
        Index("ix_learning_groups_owner_status", "owner_user_profile_id", "status"),
        Index(
            "ix_learning_groups_academic_class_not_null",
            "academic_class_id",
            postgresql_where=text("academic_class_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    owner_user_profile_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_learning_groups_owner_profile",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    academic_class_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "academic_classes.id",
            name="fk_learning_groups_academic_class",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'active'")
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

    memberships: Mapped[list["GroupMembership"]] = relationship(
        back_populates="learning_group"
    )


class GroupMembership(Base):
    """A historical or currently active student membership in a group."""

    __tablename__ = "group_memberships"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_group_memberships"),
        CheckConstraint(
            "status IN ('active', 'inactive')", name="ck_group_memberships_status"
        ),
        CheckConstraint(
            "(status = 'active' AND deactivated_at IS NULL) OR "
            "(status = 'inactive' AND deactivated_at IS NOT NULL)",
            name="ck_group_memberships_deactivation_state",
        ),
        CheckConstraint(
            "deactivated_at IS NULL OR deactivated_at >= joined_at",
            name="ck_group_memberships_deactivation_order",
        ),
        Index(
            "uq_group_memberships_active_group_student",
            "learning_group_id",
            "student_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index(
            "ix_group_memberships_active_student",
            "student_id",
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    learning_group_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "learning_groups.id",
            name="fk_group_memberships_learning_group",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    student_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "students.id",
            name="fk_group_memberships_student",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'active'")
    )
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    deactivated_at: Mapped[datetime | None] = mapped_column(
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

    learning_group: Mapped[LearningGroup] = relationship(back_populates="memberships")
    student: Mapped[Student] = relationship()
