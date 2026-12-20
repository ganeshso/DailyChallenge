"""Persistence models for the question bank and answer options."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Question(Base):
    """A grade-specific question-bank entry."""

    __tablename__ = "questions"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_questions"),
        CheckConstraint("btrim(question_text) <> ''", name="ck_questions_text"),
        CheckConstraint(
            "difficulty IN ('easy', 'medium', 'hard')",
            name="ck_questions_difficulty",
        ),
        CheckConstraint(
            "status IN ('draft', 'in_review', 'published', 'archived')",
            name="ck_questions_status",
        ),
        Index(
            "ix_questions_topic_status_difficulty", "topic_id", "status", "difficulty"
        ),
        Index(
            "ix_questions_class_status_difficulty",
            "academic_class_id",
            "status",
            "difficulty",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    topic_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "topics.id",
            name="fk_questions_topic",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    academic_class_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "academic_classes.id",
            name="fk_questions_academic_class",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    difficulty: Mapped[str] = mapped_column(Text, nullable=False)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'draft'")
    )
    created_by_user_profile_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_questions_author_profile",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=True,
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


class QuestionOption(Base):
    """A choice belonging to a question, including private correctness data."""

    __tablename__ = "question_options"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_question_options"),
        UniqueConstraint(
            "question_id", "display_order", name="uq_question_options_order"
        ),
        CheckConstraint("btrim(option_text) <> ''", name="ck_question_options_text"),
        CheckConstraint("display_order >= 1", name="ck_question_options_order"),
        Index(
            "uq_question_options_one_correct",
            "question_id",
            unique=True,
            postgresql_where=text("is_correct IS TRUE"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    question_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "questions.id",
            name="fk_question_options_question",
            ondelete="CASCADE",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    option_text: Mapped[str] = mapped_column(Text, nullable=False)
    display_order: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    is_correct: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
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
