"""Constrain retained automation grants to an existing schedule version."""

from alembic import op

revision = "0029_grant_version_bound"
down_revision = "0028_versioned_automation_grants"
branch_labels = None
depends_on = None


def upgrade() -> None:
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
        "automation_authorized_version > 0 AND "
        "automation_authorized_version <= version)",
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
