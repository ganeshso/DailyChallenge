"""Add frozen challenge lifecycle settings and publication counts.

Revision ID: 0020_challenge_settings
Revises: 0019_badges
"""

import sqlalchemy as sa

from alembic import op

revision = "0020_challenge_settings"
down_revision = "0019_badges"
branch_labels = None
depends_on = None


_LEGACY_GUARD = """CREATE OR REPLACE FUNCTION public.dc_challenges_lifecycle_guard()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Challenge deletion is not allowed';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'draft' OR NEW.published_at IS NOT NULL OR
           NEW.closed_at IS NOT NULL THEN
            RAISE EXCEPTION 'Challenges must be created as drafts';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR
       NEW.created_at IS DISTINCT FROM OLD.created_at OR
       NEW.created_by_user_profile_id IS DISTINCT FROM
           OLD.created_by_user_profile_id THEN
        RAISE EXCEPTION 'Challenge identity and creator are immutable';
    END IF;
    IF OLD.status = 'draft' THEN
        IF NEW.status NOT IN ('draft', 'published', 'cancelled') THEN
            RAISE EXCEPTION 'Invalid challenge lifecycle transition';
        END IF;
        IF NEW.status = 'draft' AND
           (NEW.published_at IS NOT NULL OR NEW.closed_at IS NOT NULL) THEN
            RAISE EXCEPTION 'Draft challenges cannot have lifecycle timestamps';
        END IF;
        IF NEW.status = 'cancelled' AND
           (NEW.published_at IS NOT NULL OR NEW.closed_at IS NOT NULL) THEN
            RAISE EXCEPTION 'Cancelled challenge timestamps are invalid';
        END IF;
    ELSIF OLD.status = 'published' THEN
        IF NEW.status <> 'closed' THEN
            RAISE EXCEPTION 'Published challenges can only be closed';
        END IF;
        IF NEW.learning_group_id IS DISTINCT FROM OLD.learning_group_id OR
           NEW.question_id IS DISTINCT FROM OLD.question_id OR
           NEW.challenge_date IS DISTINCT FROM OLD.challenge_date OR
           NEW.time_zone IS DISTINCT FROM OLD.time_zone OR
           NEW.closes_at IS DISTINCT FROM OLD.closes_at OR
           NEW.published_at IS DISTINCT FROM OLD.published_at THEN
            RAISE EXCEPTION 'Published challenge content is immutable';
        END IF;
        IF OLD.closed_at IS NOT NULL AND
           NEW.closed_at IS DISTINCT FROM OLD.closed_at THEN
            RAISE EXCEPTION 'Challenge close time is immutable';
        END IF;
    ELSE
        RAISE EXCEPTION 'Closed and cancelled challenges are terminal';
    END IF;
    NEW.updated_at := now();
    RETURN NEW;
END;
$$"""


def upgrade() -> None:
    op.add_column(
        "challenges",
        sa.Column(
            "lifecycle_policy_version",
            sa.Text(),
            server_default=sa.text("'legacy-current-v1'"),
            nullable=False,
        ),
        schema="public",
    )
    for name in (
        "poll_duration_minutes",
        "answer_revision_minutes",
        "participation_threshold_percent",
        "participation_evaluation_delay_minutes",
        "private_explanation_delay_minutes",
        "early_completion_threshold_percent",
    ):
        op.add_column(
            "challenges",
            sa.Column(name, sa.SmallInteger(), nullable=True),
            schema="public",
        )
    for name in (
        "eligible_participant_count",
        "participation_required_count",
        "early_completion_required_count",
    ):
        op.add_column(
            "challenges", sa.Column(name, sa.Integer(), nullable=True), schema="public"
        )

    # Existing challenges remain legacy, without guessed settings or backfill.
    op.create_check_constraint(
        "ck_challenges_lifecycle_policy_version",
        "challenges",
        "lifecycle_policy_version IN ('legacy-current-v1', 'participation-v1')",
        schema="public",
    )
    op.create_check_constraint(
        "ck_challenges_lifecycle_settings",
        "challenges",
        "(lifecycle_policy_version='legacy-current-v1' AND "
        "poll_duration_minutes IS NULL AND answer_revision_minutes IS NULL AND "
        "participation_threshold_percent IS NULL AND "
        "participation_evaluation_delay_minutes IS NULL AND "
        "private_explanation_delay_minutes IS NULL AND "
        "early_completion_threshold_percent IS NULL) OR "
        "(lifecycle_policy_version='participation-v1' AND "
        "poll_duration_minutes IS NOT NULL AND "
        "poll_duration_minutes BETWEEN 1 AND 600 AND "
        "answer_revision_minutes IS NOT NULL AND "
        "answer_revision_minutes BETWEEN 1 AND 60 AND "
        "participation_threshold_percent IS NOT NULL AND "
        "participation_threshold_percent BETWEEN 1 AND 100 AND "
        "participation_evaluation_delay_minutes IS NOT NULL AND "
        "participation_evaluation_delay_minutes BETWEEN 1 AND 600 AND "
        "private_explanation_delay_minutes IS NOT NULL AND "
        "private_explanation_delay_minutes BETWEEN 1 AND 600 AND "
        "early_completion_threshold_percent IS NOT NULL AND "
        "early_completion_threshold_percent BETWEEN 1 AND 100)",
        schema="public",
    )
    op.create_check_constraint(
        "ck_challenges_participation_counts",
        "challenges",
        "(eligible_participant_count IS NULL AND "
        "participation_required_count IS NULL AND "
        "early_completion_required_count IS NULL) OR "
        "(eligible_participant_count IS NOT NULL AND "
        "eligible_participant_count > 0 AND "
        "participation_required_count IS NOT NULL AND "
        "participation_required_count BETWEEN 1 AND eligible_participant_count AND "
        "early_completion_required_count IS NOT NULL AND "
        "early_completion_required_count BETWEEN 1 AND eligible_participant_count)",
        schema="public",
    )
    op.create_check_constraint(
        "ck_challenges_lifecycle_policy_snapshot",
        "challenges",
        "lifecycle_policy_version='legacy-current-v1' OR "
        "(status IN ('draft', 'cancelled') AND eligible_participant_count IS NULL "
        "AND participation_required_count IS NULL AND "
        "early_completion_required_count IS NULL) OR "
        "(status IN ('published', 'closed') AND eligible_participant_count IS NOT NULL "
        "AND participation_required_count IS NOT NULL AND "
        "early_completion_required_count IS NOT NULL)",
        schema="public",
    )

    op.drop_constraint(
        "ck_challenges_lifecycle_timestamps", "challenges", schema="public"
    )
    op.create_check_constraint(
        "ck_challenges_lifecycle_timestamps",
        "challenges",
        "((status IN ('draft', 'cancelled') AND published_at IS NULL AND "
        "closed_at IS NULL) OR (status='published' AND published_at IS NOT NULL "
        "AND closed_at IS NULL) OR (status='closed' AND published_at IS NOT NULL "
        "AND closed_at IS NOT NULL)) AND "
        "(published_at IS NULL OR closes_at > published_at) AND "
        "(closed_at IS NULL OR closed_at >= published_at) AND "
        "(lifecycle_policy_version <> 'participation-v1' OR "
        "status IN ('draft', 'cancelled') OR closes_at = published_at + "
        "poll_duration_minutes * interval '1 minute')",
        schema="public",
    )

    op.execute(
        """CREATE OR REPLACE FUNCTION public.dc_challenges_lifecycle_guard()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'Challenge deletion is not allowed';
            END IF;
            IF TG_OP = 'INSERT' THEN
                IF NEW.status <> 'draft' OR NEW.published_at IS NOT NULL OR
                   NEW.closed_at IS NOT NULL THEN
                    RAISE EXCEPTION 'Challenges must be created as drafts';
                END IF;
                RETURN NEW;
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id OR
               NEW.created_at IS DISTINCT FROM OLD.created_at OR
               NEW.created_by_user_profile_id IS DISTINCT FROM
                   OLD.created_by_user_profile_id THEN
                RAISE EXCEPTION 'Challenge identity and creator are immutable';
            END IF;
            IF OLD.status = 'draft' THEN
                IF NEW.status NOT IN ('draft', 'published', 'cancelled') THEN
                    RAISE EXCEPTION 'Invalid challenge lifecycle transition';
                END IF;
                IF NEW.status = 'draft' AND
                   (NEW.published_at IS NOT NULL OR NEW.closed_at IS NOT NULL) THEN
                    RAISE EXCEPTION 'Draft challenges cannot have lifecycle timestamps';
                END IF;
                IF NEW.status = 'cancelled' AND
                   (NEW.published_at IS NOT NULL OR NEW.closed_at IS NOT NULL) THEN
                    RAISE EXCEPTION 'Cancelled challenge timestamps are invalid';
                END IF;
            ELSIF OLD.status = 'published' THEN
                IF NEW.status <> 'closed' THEN
                    RAISE EXCEPTION 'Published challenges can only be closed';
                END IF;
                IF NEW.learning_group_id IS DISTINCT FROM OLD.learning_group_id OR
                   NEW.question_id IS DISTINCT FROM OLD.question_id OR
                   NEW.challenge_date IS DISTINCT FROM OLD.challenge_date OR
                   NEW.time_zone IS DISTINCT FROM OLD.time_zone OR
                   NEW.closes_at IS DISTINCT FROM OLD.closes_at OR
                   NEW.published_at IS DISTINCT FROM OLD.published_at OR
                   NEW.lifecycle_policy_version IS DISTINCT FROM
                       OLD.lifecycle_policy_version OR
                   NEW.poll_duration_minutes IS DISTINCT FROM
                       OLD.poll_duration_minutes OR
                   NEW.answer_revision_minutes IS DISTINCT FROM
                       OLD.answer_revision_minutes OR
                   NEW.participation_threshold_percent IS DISTINCT FROM
                       OLD.participation_threshold_percent OR
                   NEW.participation_evaluation_delay_minutes IS DISTINCT FROM
                       OLD.participation_evaluation_delay_minutes OR
                   NEW.private_explanation_delay_minutes IS DISTINCT FROM
                       OLD.private_explanation_delay_minutes OR
                   NEW.early_completion_threshold_percent IS DISTINCT FROM
                       OLD.early_completion_threshold_percent OR
                   NEW.eligible_participant_count IS DISTINCT FROM
                       OLD.eligible_participant_count OR
                   NEW.participation_required_count IS DISTINCT FROM
                       OLD.participation_required_count OR
                   NEW.early_completion_required_count IS DISTINCT FROM
                       OLD.early_completion_required_count THEN
                    RAISE EXCEPTION 'Published challenge content is immutable';
                END IF;
                IF OLD.closed_at IS NOT NULL AND
                   NEW.closed_at IS DISTINCT FROM OLD.closed_at THEN
                    RAISE EXCEPTION 'Challenge close time is immutable';
                END IF;
            ELSE
                RAISE EXCEPTION 'Closed and cancelled challenges are terminal';
            END IF;
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$"""
    )
    op.execute(
        """CREATE OR REPLACE FUNCTION public.dc_challenge_publication_snapshot_check()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE actual_count integer;
        BEGIN
            IF OLD.status <> 'published' AND NEW.status = 'published' THEN
                SELECT count(*) INTO actual_count
                FROM public.challenge_participants WHERE challenge_id = NEW.id;
                IF actual_count < 1 THEN
                    RAISE EXCEPTION
                        'Published challenges require a participant snapshot';
                END IF;
                IF NEW.lifecycle_policy_version = 'participation-v1' AND
                   (NEW.eligible_participant_count <> actual_count OR
                    NEW.participation_required_count < 1 OR
                    NEW.participation_required_count > actual_count OR
                    NEW.early_completion_required_count < 1 OR
                    NEW.early_completion_required_count > actual_count OR
                    NEW.closes_at <> NEW.published_at +
                        NEW.poll_duration_minutes * interval '1 minute' OR
                    NEW.participation_required_count <> ceil(
                        actual_count * NEW.participation_threshold_percent / 100.0
                    ) OR
                    NEW.early_completion_required_count <> ceil(
                        actual_count * NEW.early_completion_threshold_percent / 100.0
                    )) THEN
                    RAISE EXCEPTION 'Lifecycle publication snapshot is inconsistent';
                END IF;
            END IF;
            RETURN NULL;
        END;
        $$"""
    )


def downgrade() -> None:
    op.execute(_LEGACY_GUARD)
    op.execute(
        """CREATE OR REPLACE FUNCTION public.dc_challenge_publication_snapshot_check()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.status <> 'published' AND NEW.status = 'published' AND
               NOT EXISTS (SELECT 1 FROM public.challenge_participants
                           WHERE challenge_id = NEW.id) THEN
                RAISE EXCEPTION 'Published challenges require a participant snapshot';
            END IF;
            RETURN NULL;
        END;
        $$"""
    )
    op.drop_constraint(
        "ck_challenges_lifecycle_timestamps", "challenges", schema="public"
    )
    op.create_check_constraint(
        "ck_challenges_lifecycle_timestamps",
        "challenges",
        "((status IN ('draft', 'cancelled') AND published_at IS NULL AND "
        "closed_at IS NULL) OR (status='published' AND published_at IS NOT NULL "
        "AND closed_at IS NULL) OR (status='closed' AND published_at IS NOT NULL "
        "AND closed_at IS NOT NULL)) AND (published_at IS NULL OR "
        "closes_at > published_at) AND (closed_at IS NULL OR "
        "closed_at >= published_at)",
        schema="public",
    )
    for name in (
        "ck_challenges_lifecycle_policy_snapshot",
        "ck_challenges_participation_counts",
        "ck_challenges_lifecycle_settings",
        "ck_challenges_lifecycle_policy_version",
    ):
        op.drop_constraint(name, "challenges", schema="public")
    for name in (
        "early_completion_required_count",
        "participation_required_count",
        "eligible_participant_count",
        "early_completion_threshold_percent",
        "private_explanation_delay_minutes",
        "participation_evaluation_delay_minutes",
        "participation_threshold_percent",
        "answer_revision_minutes",
        "poll_duration_minutes",
        "lifecycle_policy_version",
    ):
        op.drop_column("challenges", name, schema="public")
