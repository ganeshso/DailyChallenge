"""Persistence models for subjects, topics, and grade applicability."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.modules.classes.models import AcademicClass


class Subject(Base):
    """A top-level academic subject catalog entry."""

    __tablename__ = "subjects"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_subjects"),
        CheckConstraint("btrim(name) <> ''", name="ck_subjects_name"),
        CheckConstraint("status IN ('active', 'inactive')", name="ck_subjects_status"),
        Index("uq_subjects_name_lower", func.lower(text("name")), unique=True),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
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

    topics: Mapped[list["Topic"]] = relationship(back_populates="subject")


class Topic(Base):
    """An ordered learning topic within one subject."""

    __tablename__ = "topics"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_topics"),
        CheckConstraint("btrim(name) <> ''", name="ck_topics_name"),
        CheckConstraint("display_order >= 0", name="ck_topics_display_order"),
        CheckConstraint("status IN ('active', 'inactive')", name="ck_topics_status"),
        Index(
            "uq_topics_subject_name_lower",
            "subject_id",
            func.lower(text("name")),
            unique=True,
        ),
        Index(
            "ix_topics_subject_status_order", "subject_id", "status", "display_order"
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    subject_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "subjects.id",
            name="fk_topics_subject",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    display_order: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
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

    subject: Mapped[Subject] = relationship(back_populates="topics")
    academic_classes: Mapped[list[AcademicClass]] = relationship(
        secondary="topic_academic_classes", viewonly=True
    )


class TopicAcademicClass(Base):
    """Associates a topic with each applicable academic grade."""

    __tablename__ = "topic_academic_classes"
    __table_args__ = (
        PrimaryKeyConstraint(
            "topic_id", "academic_class_id", name="pk_topic_academic_classes"
        ),
        Index("ix_topic_academic_classes_academic_class_id", "academic_class_id"),
    )

    topic_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "topics.id",
            name="fk_topic_academic_classes_topic",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    academic_class_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "academic_classes.id",
            name="fk_topic_academic_classes_academic_class",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
