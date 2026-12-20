"""Minimal student record persistence."""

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
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.modules.classes.models import AcademicClass
from app.modules.users.models import UserProfile


class Student(Base):
    """A minimal educational participant record."""

    __tablename__ = "students"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_students"),
        UniqueConstraint("user_profile_id", name="uq_students_user_profile_id"),
        CheckConstraint("btrim(display_name) <> ''", name="ck_students_display_name"),
        CheckConstraint("status IN ('active', 'inactive')", name="ck_students_status"),
        Index("ix_students_academic_class_status", "academic_class_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_profile_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_students_user_profile",
            ondelete="SET NULL",
            onupdate="RESTRICT",
        ),
        nullable=True,
    )
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    academic_class_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "academic_classes.id",
            name="fk_students_academic_class",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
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

    academic_class: Mapped[AcademicClass] = relationship(back_populates="students")
    user_profile: Mapped[UserProfile | None] = relationship()
