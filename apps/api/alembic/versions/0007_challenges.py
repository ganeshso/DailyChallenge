"""Add daily challenge persistence and lifecycle protection.

Revision ID: 0007_challenges
Revises: 0006_questions_and_options
"""

import sqlalchemy as sa

from alembic import op

revision = "0007_challenges"
down_revision = "0006_questions_and_options"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "challenges",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("learning_group_id", sa.Uuid(), nullable=False),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_profile_id", sa.Uuid(), nullable=False),
        sa.Column("challenge_date", sa.Date(), nullable=False),
        sa.Column("time_zone", sa.Text(), nullable=False),
        sa.Column(
            "status", sa.Text(), server_default=sa.text("'draft'"), nullable=False
        ),
        sa.Column("closes_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_challenges"),
        sa.ForeignKeyConstraint(
            ["learning_group_id"],
            ["public.learning_groups.id"],
            name="fk_challenges_group",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["public.questions.id"],
            name="fk_challenges_question",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_profile_id"],
            ["public.user_profiles.id"],
            name="fk_challenges_creator",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.UniqueConstraint(
            "learning_group_id", "challenge_date", name="uq_challenges_group_date"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'closed', 'cancelled')",
            name="ck_challenges_status",
        ),
        sa.CheckConstraint(
            "btrim(time_zone) <> ''", name="ck_challenges_timezone_nonblank"
        ),
        sa.CheckConstraint(
            "((status IN ('draft', 'cancelled') AND published_at IS NULL "
            "AND closed_at IS NULL) OR (status = 'published' "
            "AND published_at IS NOT NULL AND closed_at IS NULL) OR "
            "(status = 'closed' AND published_at IS NOT NULL "
            "AND closed_at IS NOT NULL)) AND "
            "(published_at IS NULL OR closes_at > published_at) AND "
            "(closed_at IS NULL OR closed_at >= published_at)",
            name="ck_challenges_lifecycle_timestamps",
        ),
        schema="public",
    )
    op.create_index(
        "ix_challenges_status_closes_at",
        "challenges",
        ["status", "closes_at"],
        schema="public",
    )
    op.create_index(
        "ix_challenges_question_id", "challenges", ["question_id"], schema="public"
    )
    op.execute("ALTER TABLE public.challenges ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON public.challenges FROM PUBLIC, anon, authenticated")
    op.execute("""
        CREATE FUNCTION public.dc_challenges_lifecycle_guard()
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
        $$
    """)
    op.execute("""
        CREATE TRIGGER trg_challenges_lifecycle_guard
        BEFORE INSERT OR UPDATE OR DELETE ON public.challenges
        FOR EACH ROW EXECUTE FUNCTION public.dc_challenges_lifecycle_guard()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_challenges_lifecycle_guard ON public.challenges")
    op.drop_index("ix_challenges_question_id", table_name="challenges", schema="public")
    op.drop_index(
        "ix_challenges_status_closes_at", table_name="challenges", schema="public"
    )
    op.drop_table("challenges", schema="public")
    op.execute("DROP FUNCTION public.dc_challenges_lifecycle_guard()")
