"""Bind automation authorization to the approved schedule version."""

import sqlalchemy as sa

from alembic import op

revision = "0028_versioned_automation_grants"
down_revision = "0027_schedule_auth_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "challenge_publication_schedules",
        sa.Column("automation_authorized_version", sa.Integer(), nullable=True),
        schema="public",
    )
    op.execute(
        """
        UPDATE public.challenge_publication_schedules
        SET automation_authorized_version = approved_version
        WHERE automation_authorized_by_user_profile_id IS NOT NULL
        """
    )
    op.drop_constraint(
        "ck_challenge_publication_schedules_grant_provenance",
        "challenge_publication_schedules",
        schema="public",
        type_="check",
    )
    op.create_check_constraint(
        "ck_challenge_publication_schedules_grant_provenance",
        "challenge_publication_schedules",
        "(automation_authorized_by_user_profile_id IS NULL AND "
        "automation_authorized_at IS NULL AND "
        "automation_authorized_version IS NULL AND "
        "automation_revoked_at IS NULL) OR "
        "(automation_authorized_by_user_profile_id IS NOT NULL AND "
        "automation_authorized_at IS NOT NULL AND "
        "automation_authorized_version IS NOT NULL AND "
        "automation_authorized_version > 0)",
        schema="public",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_challenge_publication_schedules_grant_provenance",
        "challenge_publication_schedules",
        schema="public",
        type_="check",
    )
    op.create_check_constraint(
        "ck_challenge_publication_schedules_grant_provenance",
        "challenge_publication_schedules",
        "(automation_authorized_by_user_profile_id IS NULL AND "
        "automation_authorized_at IS NULL AND automation_revoked_at IS NULL) OR "
        "(automation_authorized_by_user_profile_id IS NOT NULL AND "
        "automation_authorized_at IS NOT NULL)",
        schema="public",
    )
    op.drop_column(
        "challenge_publication_schedules",
        "automation_authorized_version",
        schema="public",
    )
