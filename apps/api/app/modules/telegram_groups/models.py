"""Persistence for approved Telegram group destinations."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TelegramGroupMapping(Base):
    """One internal group and one Telegram chat, with retained deactivation history."""

    __tablename__ = "telegram_group_mappings"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_telegram_group_mappings"),
        UniqueConstraint(
            "learning_group_id", name="uq_telegram_group_mappings_learning_group"
        ),
        UniqueConstraint(
            "telegram_chat_id", name="uq_telegram_group_mappings_telegram_chat"
        ),
        CheckConstraint(
            "registration_status IN ('active', 'inactive')",
            name="ck_telegram_group_mappings_status",
        ),
        Index(
            "ix_telegram_group_mappings_registered_by", "registered_by_user_profile_id"
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    learning_group_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "learning_groups.id",
            name="fk_telegram_group_mappings_group",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    registration_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'active'")
    )
    registered_by_user_profile_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_telegram_group_mappings_registered_by",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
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
