"""Persist explicitly approved challenge publication schedules."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0026_publication_schedules"
down_revision = "0025_private_message_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "challenge_publication_schedules",
        sa.Column("challenge_id", sa.Uuid(), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("local_publication_time", sa.Time(), nullable=False),
        sa.Column("time_zone", sa.String(length=128), nullable=False),
        sa.Column(
            "missed_publication_grace_minutes",
            sa.SmallInteger(),
            server_default=sa.text("15"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default=sa.text("'scheduled'"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "approved_version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "approved_resource_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("approved_by_user_profile_id", sa.Uuid(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("automation_authorized_by_user_profile_id", sa.Uuid(), nullable=True),
        sa.Column(
            "automation_authorized_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("automation_revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint(
            "challenge_id", name="pk_challenge_publication_schedules"
        ),
        sa.ForeignKeyConstraint(
            ["challenge_id"],
            ["challenges.id"],
            name="fk_challenge_publication_schedules_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["approved_by_user_profile_id"],
            ["user_profiles.id"],
            name="fk_challenge_publication_schedules_approver",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["automation_authorized_by_user_profile_id"],
            ["user_profiles.id"],
            name="fk_challenge_publication_schedules_grantor",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('scheduled', 'needs_reapproval', 'paused', 'cancelled', "
            "'published', 'expired')",
            name="ck_challenge_publication_schedules_status",
        ),
        sa.CheckConstraint(
            "btrim(time_zone) <> ''", name="ck_challenge_publication_schedules_zone"
        ),
        sa.CheckConstraint(
            "missed_publication_grace_minutes BETWEEN 0 AND 1440",
            name="ck_challenge_publication_schedules_grace",
        ),
        sa.CheckConstraint(
            "version > 0 AND approved_version > 0 AND approved_version <= version",
            name="ck_challenge_publication_schedules_version",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(approved_resource_snapshot) = 'object'",
            name="ck_challenge_publication_schedules_snapshot",
        ),
        sa.CheckConstraint(
            "(automation_authorized_by_user_profile_id IS NULL AND "
            "automation_authorized_at IS NULL AND automation_revoked_at IS NULL) OR "
            "(automation_authorized_by_user_profile_id IS NOT NULL AND "
            "automation_authorized_at IS NOT NULL)",
            name="ck_challenge_publication_schedules_grant_provenance",
        ),
        schema="public",
    )
    op.create_index(
        "ix_challenge_publication_schedules_due",
        "challenge_publication_schedules",
        ["status", "last_checked_at", "scheduled_for", "challenge_id"],
        schema="public",
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_challenge_publication_schedules_update_audit_fields()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.challenge_id IS DISTINCT FROM OLD.challenge_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'Publication schedule identity is immutable';
            END IF;
            NEW.updated_at := clock_timestamp();
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_challenge_publication_schedules_update_audit
        BEFORE UPDATE ON public.challenge_publication_schedules
        FOR EACH ROW EXECUTE FUNCTION
        public.dc_challenge_publication_schedules_update_audit_fields();
        ALTER TABLE public.challenge_publication_schedules ENABLE ROW LEVEL SECURITY;
        REVOKE ALL ON TABLE public.challenge_publication_schedules
        FROM PUBLIC, anon, authenticated;
        """
    )


def downgrade() -> None:
    op.execute(
        """DROP TRIGGER IF EXISTS trg_challenge_publication_schedules_update_audit
        ON public.challenge_publication_schedules"""
    )
    op.drop_index(
        "ix_challenge_publication_schedules_due",
        table_name="challenge_publication_schedules",
        schema="public",
    )
    op.drop_table("challenge_publication_schedules", schema="public")
    op.execute(
        """DROP FUNCTION IF EXISTS
        public.dc_challenge_publication_schedules_update_audit_fields()"""
    )
