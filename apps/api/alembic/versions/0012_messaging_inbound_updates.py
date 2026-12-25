"""Add the provider-neutral durable inbound message inbox.

Revision ID: 0012_messaging_inbound_updates
Revises: 0011_telegram_group_mappings
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0012_messaging_inbound_updates"
down_revision = "0011_telegram_group_mappings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "messaging_inbound_updates",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("provider_account_id", sa.Text(), nullable=False),
        sa.Column("provider_update_id", sa.Text(), nullable=False),
        sa.Column("provider_sequence", sa.BigInteger(), nullable=True),
        sa.Column(
            "sequence_epoch", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("event_kind", sa.Text(), nullable=False),
        sa.Column("normalized_payload", postgresql.JSONB(), nullable=True),
        sa.Column("rate_limit_subject_digest", sa.LargeBinary(), nullable=True),
        sa.Column(
            "status", sa.Text(), server_default=sa.text("'pending'"), nullable=False
        ),
        sa.Column(
            "attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("last_error_code", sa.Text(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_messaging_inbound_updates"),
        sa.UniqueConstraint(
            "provider",
            "provider_account_id",
            "provider_update_id",
            name="uq_messaging_inbound_updates_provider_update",
        ),
        sa.CheckConstraint(
            "length(btrim(provider)) > 0 AND "
            "length(btrim(provider_account_id)) > 0 AND "
            "length(btrim(provider_update_id)) > 0",
            name="ck_messaging_inbound_updates_provider_identity",
        ),
        sa.CheckConstraint(
            "provider_sequence IS NULL OR provider_sequence >= 0",
            name="ck_messaging_inbound_updates_provider_sequence",
        ),
        sa.CheckConstraint(
            "sequence_epoch >= 0",
            name="ck_messaging_inbound_updates_sequence_epoch",
        ),
        sa.CheckConstraint(
            "event_kind IN ('poll_answer', 'private_identity_start')",
            name="ck_messaging_inbound_updates_event_kind",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'processed', 'rejected', "
            "'quarantined')",
            name="ck_messaging_inbound_updates_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name="ck_messaging_inbound_updates_attempt_count",
        ),
        sa.CheckConstraint(
            "(status = 'processing' AND claim_token IS NOT NULL "
            "AND claimed_at IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND processed_at IS NULL) OR "
            "(status <> 'processing' AND claim_token IS NULL "
            "AND claimed_at IS NULL AND lease_expires_at IS NULL "
            "AND ((status = 'pending' AND processed_at IS NULL) OR "
            "(status IN ('processed', 'rejected', 'quarantined') "
            "AND processed_at IS NOT NULL)))",
            name="ck_messaging_inbound_updates_lifecycle",
        ),
    )
    op.create_index(
        "ix_messaging_inbound_updates_due",
        "messaging_inbound_updates",
        ["available_at", "received_at"],
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )
    op.create_index(
        "ix_messaging_inbound_updates_account_received",
        "messaging_inbound_updates",
        ["provider", "provider_account_id", "received_at"],
    )
    op.create_index(
        "ix_messaging_inbound_updates_rate_subject_time",
        "messaging_inbound_updates",
        [
            "provider",
            "provider_account_id",
            "rate_limit_subject_digest",
            "received_at",
        ],
        postgresql_where=sa.text("rate_limit_subject_digest IS NOT NULL"),
    )
    op.create_index(
        "ix_messaging_inbound_updates_sequence_ambiguity",
        "messaging_inbound_updates",
        ["provider", "provider_account_id"],
        postgresql_where=sa.text("last_error_code = 'sequence_boundary_ambiguous'"),
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_messaging_inbound_updates_update_audit_fields()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at
               OR NEW.received_at IS DISTINCT FROM OLD.received_at
               OR NEW.provider IS DISTINCT FROM OLD.provider
               OR NEW.provider_account_id IS DISTINCT FROM OLD.provider_account_id
               OR NEW.provider_update_id IS DISTINCT FROM OLD.provider_update_id
               OR NEW.provider_sequence IS DISTINCT FROM OLD.provider_sequence
               OR NEW.sequence_epoch IS DISTINCT FROM OLD.sequence_epoch
               OR NEW.event_kind IS DISTINCT FROM OLD.event_kind THEN
                RAISE EXCEPTION 'Inbound update identity and receipt are immutable';
            END IF;
            NEW.updated_at := clock_timestamp();
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_messaging_inbound_updates_update_audit
        BEFORE UPDATE ON public.messaging_inbound_updates
        FOR EACH ROW
        EXECUTE FUNCTION public.dc_messaging_inbound_updates_update_audit_fields();
        ALTER TABLE public.messaging_inbound_updates ENABLE ROW LEVEL SECURITY;
        REVOKE ALL ON TABLE public.messaging_inbound_updates
        FROM PUBLIC, anon, authenticated;
        """
    )


def downgrade() -> None:
    op.execute(
        """DROP TRIGGER IF EXISTS trg_messaging_inbound_updates_update_audit
        ON public.messaging_inbound_updates"""
    )
    op.drop_index(
        "ix_messaging_inbound_updates_sequence_ambiguity",
        table_name="messaging_inbound_updates",
    )
    op.drop_index(
        "ix_messaging_inbound_updates_rate_subject_time",
        table_name="messaging_inbound_updates",
    )
    op.drop_index(
        "ix_messaging_inbound_updates_account_received",
        table_name="messaging_inbound_updates",
    )
    op.drop_index(
        "ix_messaging_inbound_updates_due",
        table_name="messaging_inbound_updates",
    )
    op.drop_table("messaging_inbound_updates")
    op.execute(
        """DROP FUNCTION IF EXISTS
        public.dc_messaging_inbound_updates_update_audit_fields()"""
    )
