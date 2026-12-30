"""Retain append-only schedule approval and automation grant evidence."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0027_schedule_auth_audit"
down_revision = "0026_publication_schedules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "challenge_schedule_authorization_events",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("challenge_id", sa.Uuid(), nullable=False),
        sa.Column("schedule_version", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("actor_user_profile_id", sa.Uuid(), nullable=False),
        sa.Column(
            "approved_resource_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint(
            "id", name="pk_challenge_schedule_authorization_events"
        ),
        sa.ForeignKeyConstraint(
            ["challenge_id"],
            ["challenge_publication_schedules.challenge_id"],
            name="fk_challenge_schedule_authorization_events_schedule",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_profile_id"],
            ["user_profiles.id"],
            name="fk_challenge_schedule_authorization_events_actor",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint(
            "action IN ('schedule_approved', 'automation_authorized', "
            "'automation_revoked')",
            name="ck_challenge_schedule_authorization_events_action",
        ),
        sa.CheckConstraint(
            "schedule_version > 0",
            name="ck_challenge_schedule_authorization_events_version",
        ),
        sa.CheckConstraint(
            "action <> 'schedule_approved' OR "
            "jsonb_typeof(approved_resource_snapshot) = 'object'",
            name="ck_challenge_schedule_authorization_events_snapshot",
        ),
        schema="public",
    )
    op.create_index(
        "ix_challenge_schedule_authorization_events_challenge",
        "challenge_schedule_authorization_events",
        ["challenge_id", "occurred_at", "id"],
        schema="public",
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_challenge_schedule_authorization_events_immutable()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Schedule authorization evidence is immutable';
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_challenge_schedule_authorization_events_immutable
        BEFORE UPDATE OR DELETE ON public.challenge_schedule_authorization_events
        FOR EACH ROW EXECUTE FUNCTION
        public.dc_challenge_schedule_authorization_events_immutable();
        ALTER TABLE public.challenge_schedule_authorization_events
        ENABLE ROW LEVEL SECURITY;
        REVOKE ALL ON TABLE public.challenge_schedule_authorization_events
        FROM PUBLIC, anon, authenticated;
        """
    )


def downgrade() -> None:
    op.execute(
        """DROP TRIGGER IF EXISTS trg_challenge_schedule_authorization_events_immutable
        ON public.challenge_schedule_authorization_events"""
    )
    op.drop_index(
        "ix_challenge_schedule_authorization_events_challenge",
        table_name="challenge_schedule_authorization_events",
        schema="public",
    )
    op.drop_table("challenge_schedule_authorization_events", schema="public")
    op.execute(
        """DROP FUNCTION IF EXISTS
        public.dc_challenge_schedule_authorization_events_immutable()"""
    )
