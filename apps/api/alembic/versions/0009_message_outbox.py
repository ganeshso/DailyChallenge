"""Persist provider-neutral challenge delivery events.

Revision ID: 0009_message_outbox
Revises: 0008_challenge_participants
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0009_message_outbox"
down_revision = "0008_challenge_participants"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "message_outbox",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("challenge_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "delivery_status",
            sa.Text(),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_reference", sa.Text(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_message_outbox"),
        sa.ForeignKeyConstraint(
            ["challenge_id"],
            ["public.challenges.id"],
            name="fk_message_outbox_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.UniqueConstraint(
            "idempotency_key", name="uq_message_outbox_idempotency_key"
        ),
        sa.UniqueConstraint(
            "challenge_id", "event_type", name="uq_message_outbox_challenge_event"
        ),
        sa.CheckConstraint(
            "event_type IN ('challenge_published', 'threshold_reached', "
            "'challenge_closed')",
            name="ck_message_outbox_event_type",
        ),
        sa.CheckConstraint(
            "delivery_status IN ('pending', 'processing', 'sent', 'failed')",
            name="ck_message_outbox_delivery_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0", name="ck_message_outbox_attempt_count"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(payload) = 'object'", name="ck_message_outbox_payload_object"
        ),
        sa.CheckConstraint(
            "(delivery_status = 'processing') = (claimed_at IS NOT NULL) AND "
            "(delivery_status = 'sent') = (sent_at IS NOT NULL)",
            name="ck_message_outbox_timestamps",
        ),
        sa.CheckConstraint(
            "provider_reference IS NULL OR length(btrim(provider_reference)) > 0",
            name="ck_message_outbox_provider_reference_nonblank",
        ),
        sa.CheckConstraint(
            "event_type <> 'challenge_published' OR delivery_status <> 'sent' OR "
            "(provider_reference IS NOT NULL AND "
            "length(btrim(provider_reference)) > 0)",
            name="ck_message_outbox_published_sent_reference",
        ),
        schema="public",
    )
    op.create_index(
        "ix_message_outbox_due",
        "message_outbox",
        ["delivery_status", "available_at", "created_at"],
        schema="public",
        postgresql_where=sa.text("delivery_status = 'pending'"),
    )
    op.create_index(
        "ix_message_outbox_challenge_created",
        "message_outbox",
        ["challenge_id", "created_at"],
        schema="public",
    )
    op.execute("ALTER TABLE public.message_outbox ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON public.message_outbox FROM PUBLIC, anon, authenticated")
    op.execute("""
        CREATE FUNCTION public.dc_message_outbox_set_updated_at()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER trg_message_outbox_updated_at
        BEFORE UPDATE ON public.message_outbox
        FOR EACH ROW EXECUTE FUNCTION public.dc_message_outbox_set_updated_at()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_message_outbox_updated_at ON public.message_outbox")
    op.execute("DROP FUNCTION public.dc_message_outbox_set_updated_at()")
    op.drop_index(
        "ix_message_outbox_challenge_created",
        table_name="message_outbox",
        schema="public",
    )
    op.drop_index("ix_message_outbox_due", table_name="message_outbox", schema="public")
    op.drop_table("message_outbox", schema="public")
