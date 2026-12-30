"""API-owned persistence for provider-neutral outbox events."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    SmallInteger,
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
        ForeignKeyConstraint(
            ["challenge_id", "provider_poll_association_id"],
            [
                "provider_poll_associations.challenge_id",
                "provider_poll_associations.id",
            ],
            name="fk_message_outbox_original_poll_association",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        CheckConstraint(
            "event_type IN ('challenge_published', 'threshold_reached', "
            "'challenge_closed', 'participation_threshold_reached', "
            "'final_group_explanation', 'private_incorrect_explanation', "
            "'private_correct_congratulations')",
            name="ck_message_outbox_event_type",
        ),
        CheckConstraint(
            "(event_type IN ('final_group_explanation', "
            "'private_incorrect_explanation', "
            "'private_correct_congratulations') AND "
            "provider_poll_association_id IS NOT NULL) OR "
            "(event_type NOT IN ('final_group_explanation', "
            "'private_incorrect_explanation', "
            "'private_correct_congratulations') AND "
            "provider_poll_association_id IS NULL)",
            name="ck_message_outbox_final_group_association",
        ),
        CheckConstraint(
            "event_type <> 'final_group_explanation' OR ("
            "payload - ARRAY['challenge_id', 'learning_group_id', 'question_id', "
            "'provider_poll_association_id', 'text', 'idempotency_key'] "
            "= '{}'::jsonb AND "
            "payload ?& ARRAY['challenge_id', 'learning_group_id', 'question_id', "
            "'provider_poll_association_id', 'text', 'idempotency_key'] AND "
            "payload->>'text' IS NOT NULL AND "
            "length(btrim(payload->>'text', ' ' || chr(9) || chr(10) || chr(11) "
            "|| chr(12) || chr(13))) BETWEEN 1 AND 4096)",
            name="ck_message_outbox_final_group_payload",
        ),
        CheckConstraint(
            "event_type <> 'final_group_explanation' OR "
            "(student_id IS NULL AND finalization_id IS NULL)",
            name="ck_message_outbox_group_recipient_shape",
        ),
        CheckConstraint(
            "(event_type = 'private_incorrect_explanation' AND student_id IS NOT NULL "
            "AND finalization_id IS NOT NULL) OR "
            "(event_type = 'private_correct_congratulations' "
            "AND student_id IS NOT NULL AND finalization_id IS NOT NULL) OR "
            "(event_type NOT IN ('private_incorrect_explanation', "
            "'private_correct_congratulations') AND student_id IS NULL AND "
            "finalization_id IS NULL)",
            name="ck_message_outbox_recipient_shape",
        ),
        CheckConstraint(
            "event_type NOT IN ('private_incorrect_explanation', "
            "'private_correct_congratulations') OR ("
            "payload - ARRAY['challenge_id', 'student_id', 'history_id', "
            "'identity_id', 'provider_poll_association_id', 'text', 'idempotency_key'] "
            "= '{}'::jsonb AND payload ?& ARRAY['challenge_id', 'student_id', "
            "'history_id', 'identity_id', 'provider_poll_association_id', "
            "'text', 'idempotency_key'] AND "
            "payload->>'text' IS NOT NULL AND "
            "length(btrim(payload->>'text', ' ' || chr(9) || chr(10) || chr(11) "
            "|| chr(12) || chr(13))) BETWEEN 1 AND 4096)",
            name="ck_message_outbox_private_payload",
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
        Index(
            "uq_message_outbox_group_challenge_event",
            "challenge_id",
            "event_type",
            unique=True,
            postgresql_where=text("student_id IS NULL"),
        ),
        Index(
            "uq_message_outbox_private_challenge_student_event",
            "challenge_id",
            "student_id",
            "event_type",
            unique=True,
            postgresql_where=text("student_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["finalization_id", "challenge_id", "student_id"],
            [
                "challenge_response_finalizations.id",
                "challenge_response_finalizations.challenge_id",
                "challenge_response_finalizations.student_id",
            ],
            name="fk_message_outbox_finalization_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "challenge_participants.challenge_id",
                "challenge_participants.student_id",
            ],
            name="fk_message_outbox_private_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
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
    provider_poll_association_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True)
    )
    student_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    finalization_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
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


class MessagingInboundUpdate(Base):
    """Durable, normalized provider inbox row and deduplication tombstone."""

    __tablename__ = "messaging_inbound_updates"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_messaging_inbound_updates"),
        UniqueConstraint(
            "provider",
            "provider_account_id",
            "provider_update_id",
            name="uq_messaging_inbound_updates_provider_update",
        ),
        CheckConstraint(
            "length(btrim(provider)) > 0 AND "
            "length(btrim(provider_account_id)) > 0 AND "
            "length(btrim(provider_update_id)) > 0",
            name="ck_messaging_inbound_updates_provider_identity",
        ),
        CheckConstraint(
            "provider_sequence IS NULL OR provider_sequence >= 0",
            name="ck_messaging_inbound_updates_provider_sequence",
        ),
        CheckConstraint(
            "sequence_epoch >= 0",
            name="ck_messaging_inbound_updates_sequence_epoch",
        ),
        CheckConstraint(
            "event_kind IN ('poll_answer', 'private_identity_start', 'poll_state')",
            name="ck_messaging_inbound_updates_event_kind",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'processed', 'rejected', "
            "'quarantined')",
            name="ck_messaging_inbound_updates_status",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_messaging_inbound_updates_attempt_count",
        ),
        CheckConstraint(
            "(status = 'processing' AND claim_token IS NOT NULL "
            "AND claimed_at IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND processed_at IS NULL) OR "
            "(status <> 'processing' AND claim_token IS NULL "
            "AND claimed_at IS NULL AND lease_expires_at IS NULL "
            "AND ((status IN ('pending') AND processed_at IS NULL) OR "
            "(status IN ('processed', 'rejected', 'quarantined') "
            "AND processed_at IS NOT NULL)))",
            name="ck_messaging_inbound_updates_lifecycle",
        ),
        Index(
            "ix_messaging_inbound_updates_due",
            "available_at",
            "received_at",
            postgresql_where=text("status IN ('pending', 'processing')"),
        ),
        Index(
            "ix_messaging_inbound_updates_account_received",
            "provider",
            "provider_account_id",
            "received_at",
        ),
        Index(
            "ix_messaging_inbound_updates_rate_subject_time",
            "provider",
            "provider_account_id",
            "rate_limit_subject_digest",
            "received_at",
            postgresql_where=text("rate_limit_subject_digest IS NOT NULL"),
        ),
        Index(
            "ix_messaging_inbound_updates_sequence_ambiguity",
            "provider",
            "provider_account_id",
            postgresql_where=text("last_error_code = 'sequence_boundary_ambiguous'"),
        ),
        Index(
            "ix_messaging_inbound_updates_poll_association",
            "provider_poll_association_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    provider_account_id: Mapped[str] = mapped_column(Text, nullable=False)
    provider_update_id: Mapped[str] = mapped_column(Text, nullable=False)
    provider_sequence: Mapped[int | None] = mapped_column(BigInteger)
    sequence_epoch: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    event_kind: Mapped[str] = mapped_column(Text, nullable=False)
    provider_poll_association_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "provider_poll_associations.id",
            name="fk_messaging_inbound_updates_poll_association",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        )
    )
    normalized_payload: Mapped[dict[str, object] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql")
    )
    rate_limit_subject_digest: Mapped[bytes | None] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
    )
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    last_error_code: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        server_onupdate=FetchedValue(),
    )


class ProviderPollAssociation(Base):
    """Immutable lookup from an original provider poll to its publication."""

    __tablename__ = "provider_poll_associations"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_provider_poll_associations"),
        UniqueConstraint(
            "publication_outbox_id",
            name="uq_provider_poll_associations_publication",
        ),
        UniqueConstraint(
            "provider",
            "provider_account_id",
            "provider_poll_id",
            name="uq_provider_poll_associations_provider_poll",
        ),
        CheckConstraint(
            "length(btrim(provider)) > 0 AND "
            "length(btrim(provider_account_id)) > 0 AND "
            "length(btrim(provider_poll_id)) > 0 AND "
            "length(btrim(provider_chat_id)) > 0 AND "
            "length(btrim(provider_message_id)) > 0",
            name="ck_provider_poll_associations_provider_identity",
        ),
        CheckConstraint(
            "jsonb_typeof(option_id_order) = 'array' AND "
            "jsonb_array_length(option_id_order) BETWEEN 2 AND 12",
            name="ck_provider_poll_associations_option_order",
        ),
        CheckConstraint(
            "jsonb_typeof(provider_option_id_map) = 'object'",
            name="ck_provider_poll_associations_option_map",
        ),
        ForeignKeyConstraint(
            ["challenge_id"],
            ["challenges.id"],
            name="fk_provider_poll_associations_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        UniqueConstraint(
            "challenge_id", "id", name="uq_provider_poll_associations_challenge_id"
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    challenge_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    publication_outbox_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "message_outbox.id",
            name="fk_provider_poll_associations_publication",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    provider_account_id: Mapped[str] = mapped_column(Text, nullable=False)
    provider_poll_id: Mapped[str] = mapped_column(Text, nullable=False)
    provider_chat_id: Mapped[str] = mapped_column(Text, nullable=False)
    provider_message_id: Mapped[str] = mapped_column(Text, nullable=False)
    option_id_order: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False
    )
    provider_option_id_map: Mapped[dict[str, str]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False
    )
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


class ProviderPollClosureEvidence(Base):
    """Immutable authoritative closure evidence for an original provider poll."""

    __tablename__ = "provider_poll_closure_evidence"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_provider_poll_closure_evidence"),
        CheckConstraint(
            "evidence_source IN ('stop_poll_result', 'telegram_poll_update')",
            name="ck_provider_poll_closure_evidence_source",
        ),
        CheckConstraint(
            "(evidence_source = 'stop_poll_result' AND close_outbox_id IS NOT NULL "
            "AND inbound_update_id IS NULL) OR "
            "(evidence_source = 'telegram_poll_update' AND "
            "inbound_update_id IS NOT NULL AND close_outbox_id IS NULL)",
            name="ck_provider_poll_closure_evidence_reference_shape",
        ),
        ForeignKeyConstraint(
            ["challenge_id", "provider_poll_association_id"],
            [
                "provider_poll_associations.challenge_id",
                "provider_poll_associations.id",
            ],
            name="fk_provider_poll_closure_evidence_poll_association",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["close_outbox_id"],
            ["message_outbox.id"],
            name="fk_provider_poll_closure_evidence_close_outbox",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["inbound_update_id"],
            ["messaging_inbound_updates.id"],
            name="fk_provider_poll_closure_evidence_inbound_update",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        UniqueConstraint(
            "close_outbox_id", name="uq_provider_poll_closure_evidence_close_outbox"
        ),
        UniqueConstraint(
            "inbound_update_id", name="uq_provider_poll_closure_evidence_inbound"
        ),
        Index(
            "ix_provider_poll_closure_evidence_challenge_poll",
            "challenge_id",
            "provider_poll_association_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    challenge_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    provider_poll_association_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    evidence_source: Mapped[str] = mapped_column(Text, nullable=False)
    close_outbox_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    inbound_update_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


class ChallengeResponse(Base):
    """Current answer or withdrawal for one publication-time participant."""

    __tablename__ = "challenge_responses"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_challenge_responses"),
        UniqueConstraint(
            "challenge_id", "student_id", name="uq_challenge_responses_participant"
        ),
        UniqueConstraint(
            "id",
            "challenge_id",
            "student_id",
            name="uq_challenge_responses_id_participant",
        ),
        UniqueConstraint(
            "last_inbound_update_id",
            name="uq_challenge_responses_last_inbound_update",
        ),
        CheckConstraint(
            "status IN ('answered', 'retracted')",
            name="ck_challenge_responses_status",
        ),
        CheckConstraint(
            "(status = 'answered' AND selected_question_option_id IS NOT NULL "
            "AND selected_option_index IS NOT NULL) OR "
            "(status = 'retracted' AND selected_question_option_id IS NULL "
            "AND selected_option_index IS NULL)",
            name="ck_challenge_responses_selection",
        ),
        CheckConstraint(
            "selected_option_index IS NULL OR selected_option_index BETWEEN 0 AND 11",
            name="ck_challenge_responses_option_index",
        ),
        CheckConstraint(
            "last_sequence_epoch >= 0 AND last_provider_sequence >= 0",
            name="ck_challenge_responses_sequence",
        ),
        ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "challenge_participants.challenge_id",
                "challenge_participants.student_id",
            ],
            name="fk_challenge_responses_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        Index("ix_challenge_responses_student_challenge", "student_id", "challenge_id"),
        Index(
            "ix_challenge_responses_answered_challenge",
            "challenge_id",
            "student_id",
            postgresql_where=text("status = 'answered'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    challenge_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    student_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    selected_question_option_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "question_options.id",
            name="fk_challenge_responses_question_option",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        )
    )
    selected_option_index: Mapped[int | None] = mapped_column(SmallInteger)
    last_inbound_update_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "messaging_inbound_updates.id",
            name="fk_challenge_responses_last_inbound_update",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    last_sequence_epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    last_provider_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.clock_timestamp(),
        server_onupdate=FetchedValue(),
    )


class ChallengeResponseHistory(Base):
    """Append-only record of each accepted newer answer or withdrawal."""

    __tablename__ = "challenge_response_history"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_challenge_response_history"),
        UniqueConstraint(
            "inbound_update_id", name="uq_challenge_response_history_inbound_update"
        ),
        UniqueConstraint(
            "id",
            "challenge_id",
            "student_id",
            name="uq_challenge_response_history_id_participant",
        ),
        CheckConstraint(
            "action IN ('answered', 'retracted')",
            name="ck_challenge_response_history_action",
        ),
        CheckConstraint(
            "acceptance_disposition IN ('applied_current', 'stale_sequence')",
            name="ck_challenge_response_history_acceptance_disposition",
        ),
        CheckConstraint(
            "(action = 'answered' AND selected_question_option_id IS NOT NULL "
            "AND selected_option_index IS NOT NULL) OR "
            "(action = 'retracted' AND selected_question_option_id IS NULL "
            "AND selected_option_index IS NULL)",
            name="ck_challenge_response_history_selection",
        ),
        CheckConstraint(
            "selected_option_index IS NULL OR selected_option_index BETWEEN 0 AND 11",
            name="ck_challenge_response_history_option_index",
        ),
        CheckConstraint(
            "sequence_epoch >= 0 AND provider_sequence >= 0",
            name="ck_challenge_response_history_sequence",
        ),
        ForeignKeyConstraint(
            ["challenge_response_id", "challenge_id", "student_id"],
            [
                "challenge_responses.id",
                "challenge_responses.challenge_id",
                "challenge_responses.student_id",
            ],
            name="fk_challenge_response_history_response_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "challenge_participants.challenge_id",
                "challenge_participants.student_id",
            ],
            name="fk_challenge_response_history_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        Index(
            "ix_challenge_response_history_participant_time",
            "challenge_id",
            "student_id",
            "recorded_at",
            "id",
        ),
        Index(
            "uq_challenge_response_history_applied_sequence",
            "challenge_id",
            "student_id",
            "sequence_epoch",
            "provider_sequence",
            unique=True,
            postgresql_where=text("acceptance_disposition = 'applied_current'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    challenge_response_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    challenge_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    student_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    inbound_update_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "messaging_inbound_updates.id",
            name="fk_challenge_response_history_inbound_update",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    external_identity_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "student_external_identities.id",
            name="fk_challenge_response_history_external_identity",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    provider_poll_association_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "provider_poll_associations.id",
            name="fk_challenge_response_history_poll_association",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(Text, nullable=False)
    acceptance_disposition: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'applied_current'")
    )
    selected_option_index: Mapped[int | None] = mapped_column(SmallInteger)
    selected_question_option_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "question_options.id",
            name="fk_challenge_response_history_question_option",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        )
    )
    sequence_epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    provider_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


class ChallengeResponseFinalization(Base):
    """Immutable terminal answer evidence for one participation-v1 participant."""

    __tablename__ = "challenge_response_finalizations"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_challenge_response_finalizations"),
        UniqueConstraint(
            "id",
            "challenge_id",
            "student_id",
            name="uq_challenge_response_finalizations_id_participant",
        ),
        UniqueConstraint(
            "challenge_id",
            "student_id",
            name="uq_challenge_response_finalizations_participant",
        ),
        CheckConstraint(
            "outcome IN ('answered', 'withdrawn', 'unanswered')",
            name="ck_challenge_response_finalizations_outcome",
        ),
        CheckConstraint(
            "length(btrim(lifecycle_policy_version)) > 0",
            name="ck_challenge_response_finalizations_policy",
        ),
        CheckConstraint(
            "((outcome = 'unanswered' AND first_valid_received_at IS NULL "
            "AND revision_deadline_at IS NULL AND final_response_history_id IS NULL) "
            "OR (outcome IN ('answered', 'withdrawn') "
            "AND first_valid_received_at IS NOT NULL "
            "AND revision_deadline_at IS NOT NULL "
            "AND final_response_history_id IS NOT NULL))",
            name="ck_challenge_response_finalizations_evidence_shape",
        ),
        ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "challenge_participants.challenge_id",
                "challenge_participants.student_id",
            ],
            name="fk_challenge_response_finalizations_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["final_response_history_id", "challenge_id", "student_id"],
            [
                "challenge_response_history.id",
                "challenge_response_history.challenge_id",
                "challenge_response_history.student_id",
            ],
            name="fk_challenge_response_finalizations_history",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        Index(
            "ix_challenge_response_finalizations_student_challenge",
            "student_id",
            "challenge_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    challenge_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    student_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    first_valid_received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    revision_deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    finalized_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    final_response_history_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    lifecycle_policy_version: Mapped[str] = mapped_column(Text, nullable=False)
