"""Persist Admin-confirmed Telegram group destinations.

Revision ID: 0011_telegram_group_mappings
Revises: 0010_outbox_refs
"""

import sqlalchemy as sa

from alembic import op

revision = "0011_telegram_group_mappings"
down_revision = "0010_outbox_refs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telegram_group_mappings",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("learning_group_id", sa.Uuid(), nullable=False),
        sa.Column("telegram_chat_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "registration_status",
            sa.Text(),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column("registered_by_user_profile_id", sa.Uuid(), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name="pk_telegram_group_mappings"),
        sa.UniqueConstraint(
            "learning_group_id", name="uq_telegram_group_mappings_learning_group"
        ),
        sa.UniqueConstraint(
            "telegram_chat_id", name="uq_telegram_group_mappings_telegram_chat"
        ),
        sa.CheckConstraint(
            "registration_status IN ('active', 'inactive')",
            name="ck_telegram_group_mappings_status",
        ),
        sa.ForeignKeyConstraint(
            ["learning_group_id"],
            ["learning_groups.id"],
            name="fk_telegram_group_mappings_group",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["registered_by_user_profile_id"],
            ["user_profiles.id"],
            name="fk_telegram_group_mappings_registered_by",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
    )
    op.create_index(
        "ix_telegram_group_mappings_registered_by",
        "telegram_group_mappings",
        ["registered_by_user_profile_id"],
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_telegram_group_mappings_update_audit_fields()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'Telegram mapping identity is immutable';
            END IF;
            NEW.updated_at := clock_timestamp();
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_telegram_group_mappings_update_audit
        BEFORE UPDATE ON public.telegram_group_mappings
        FOR EACH ROW
        EXECUTE FUNCTION public.dc_telegram_group_mappings_update_audit_fields();
        ALTER TABLE public.telegram_group_mappings ENABLE ROW LEVEL SECURITY;
        REVOKE ALL ON TABLE public.telegram_group_mappings
        FROM PUBLIC, anon, authenticated;
    """
    )


def downgrade() -> None:
    op.execute(
        """DROP TRIGGER IF EXISTS trg_telegram_group_mappings_update_audit
        ON public.telegram_group_mappings"""
    )
    op.drop_index(
        "ix_telegram_group_mappings_registered_by", table_name="telegram_group_mappings"
    )
    op.drop_table("telegram_group_mappings")
    op.execute(
        """DROP FUNCTION IF EXISTS
        public.dc_telegram_group_mappings_update_audit_fields()"""
    )
