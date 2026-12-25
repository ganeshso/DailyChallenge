"""Persist original poll identity and frozen option mapping.

Revision ID: 0015_provider_poll_associations
Revises: 0014_identity_lifecycle
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0015_provider_poll_associations"
down_revision = "0014_identity_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_poll_associations",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("publication_outbox_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("provider_account_id", sa.Text(), nullable=False),
        sa.Column("provider_poll_id", sa.Text(), nullable=False),
        sa.Column("provider_chat_id", sa.Text(), nullable=False),
        sa.Column("provider_message_id", sa.Text(), nullable=False),
        sa.Column(
            "option_id_order", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "provider_option_id_map",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "published_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(btrim(provider)) > 0 AND "
            "length(btrim(provider_account_id)) > 0 AND "
            "length(btrim(provider_poll_id)) > 0 AND "
            "length(btrim(provider_chat_id)) > 0 AND "
            "length(btrim(provider_message_id)) > 0",
            name="ck_provider_poll_associations_provider_identity",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(option_id_order) = 'array' AND "
            "jsonb_array_length(option_id_order) BETWEEN 2 AND 12",
            name="ck_provider_poll_associations_option_order",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(provider_option_id_map) = 'object'",
            name="ck_provider_poll_associations_option_map",
        ),
        sa.ForeignKeyConstraint(
            ["publication_outbox_id"],
            ["message_outbox.id"],
            name="fk_provider_poll_associations_publication",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_provider_poll_associations"),
        sa.UniqueConstraint(
            "publication_outbox_id",
            name="uq_provider_poll_associations_publication",
        ),
        sa.UniqueConstraint(
            "provider",
            "provider_account_id",
            "provider_poll_id",
            name="uq_provider_poll_associations_provider_poll",
        ),
    )
    op.execute(
        "ALTER TABLE public.provider_poll_associations ENABLE ROW LEVEL SECURITY; "
        "REVOKE ALL ON TABLE public.provider_poll_associations "
        "FROM PUBLIC, anon, authenticated"
    )


def downgrade() -> None:
    op.drop_table("provider_poll_associations")
