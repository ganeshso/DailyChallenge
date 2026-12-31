"""Add durable rotating cursors for bounded automation stages."""

import sqlalchemy as sa

from alembic import op

revision = "0030_automation_stage_cursors"
down_revision = "0029_grant_version_bound"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "automation_stage_cursors",
        sa.Column("stage_key", sa.String(length=64), nullable=False),
        sa.Column("last_candidate_id", sa.String(length=64), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("stage_key", name="pk_automation_stage_cursors"),
        schema="public",
    )
    op.execute(
        "ALTER TABLE public.automation_stage_cursors ENABLE ROW LEVEL SECURITY; "
        "REVOKE ALL ON TABLE public.automation_stage_cursors "
        "FROM PUBLIC, anon, authenticated"
    )


def downgrade() -> None:
    op.drop_table("automation_stage_cursors", schema="public")
