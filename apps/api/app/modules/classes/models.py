"""Canonical academic grade-level catalog persistence."""

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    FetchedValue,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.modules.students.models import Student


class AcademicClass(Base):
    """A canonical grade level, not a school-specific classroom."""

    __tablename__ = "academic_classes"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_academic_classes"),
        CheckConstraint(
            "grade_level BETWEEN 1 AND 12", name="ck_academic_classes_grade_level"
        ),
        CheckConstraint(
            "status IN ('active', 'inactive')", name="ck_academic_classes_status"
        ),
        UniqueConstraint("grade_level", name="uq_academic_classes_grade_level"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    grade_level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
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

    students: Mapped[list["Student"]] = relationship(back_populates="academic_class")
