"""API-owned persistence for provider-neutral outbox events."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class MessageOutbox(Base):
    """One durable provider-neutral event for a challenge lifecycle action."""

    __tablename__ = "message_outbox"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_message_outbox"),
        UniqueConstraint("idempotency_key", name="uq_message_outbox_idempotency_key"),
        UniqueConstraint(
            "challenge_id", "event_type", name="uq_message_outbox_challenge_event"
        ),
        CheckConstraint(
            "event_type IN ('challenge_published', 'threshold_reached', "
            "'challenge_closed')",
            name="ck_message_outbox_event_type",
        ),
        CheckConstraint(
            "delivery_status IN ('pending', 'processing', 'sent', 'failed')",
            name="ck_message_outbox_delivery_status",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_message_outbox_attempt_count"),
        CheckConstraint(
            "jsonb_typeof(payload) = 'object'", name="ck_message_outbox_payload_object"
        ),
        CheckConstraint(
            "(delivery_status = 'processing') = (claimed_at IS NOT NULL) AND "
            "(delivery_status = 'sent') = (sent_at IS NOT NULL)",
            name="ck_message_outbox_timestamps",
        ),
        CheckConstraint(
            "provider_reference IS NULL OR length(btrim(provider_reference)) > 0",
            name="ck_message_outbox_provider_reference_nonblank",
        ),
        CheckConstraint(
            "event_type <> 'challenge_published' OR delivery_status <> 'sent' OR "
            "(provider_reference IS NOT NULL AND "
            "length(btrim(provider_reference)) > 0)",
            name="ck_message_outbox_published_sent_reference",
        ),
        Index(
            "ix_message_outbox_due",
            "delivery_status",
            "available_at",
            "created_at",
            postgresql_where=text("delivery_status = 'pending'"),
        ),
        Index("ix_message_outbox_challenge_created", "challenge_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    challenge_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "challenges.id",
            name="fk_message_outbox_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False
    )
    delivery_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_reference: Mapped[str | None] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        server_onupdate=FetchedValue(),
    )
