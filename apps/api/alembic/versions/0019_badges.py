"""Persist approved immutable badge definitions and award evidence.

Revision ID: 0019_badges
Revises: 0018_inbound_poll_association
"""

import sqlalchemy as sa

from alembic import op

revision = "0019_badges"
down_revision = "0018_inbound_poll_association"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "badges",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("definition_version", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("award_scope", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "code IN ('daily_star', 'maths_explorer') AND "
            "award_scope IN ('challenge', 'learning_group') AND "
            "((code = 'daily_star' AND award_scope = 'challenge') OR "
            "(code = 'maths_explorer' AND award_scope = 'learning_group'))",
            name="ck_badges_code_scope",
        ),
        sa.CheckConstraint(
            "length(btrim(definition_version)) > 0",
            name="ck_badges_definition_version_nonblank",
        ),
        sa.CheckConstraint(
            "length(btrim(display_name)) > 0",
            name="ck_badges_display_name_nonblank",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_badges"),
        sa.UniqueConstraint(
            "code", "definition_version", name="uq_badges_code_version"
        ),
        sa.UniqueConstraint(
            "id", "code", "award_scope", name="uq_badges_id_code_scope"
        ),
        schema="public",
    )
    op.create_table(
        "student_badges",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("badge_id", sa.Uuid(), nullable=False),
        sa.Column("badge_code", sa.Text(), nullable=False),
        sa.Column("award_scope", sa.Text(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("learning_group_id", sa.Uuid(), nullable=False),
        sa.Column("challenge_id", sa.Uuid(), nullable=True),
        sa.Column("triggering_settlement_id", sa.Uuid(), nullable=False),
        sa.Column(
            "awarded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "((badge_code = 'daily_star' AND award_scope = 'challenge' "
            "AND challenge_id IS NOT NULL) OR "
            "(badge_code = 'maths_explorer' AND award_scope = 'learning_group' "
            "AND challenge_id IS NULL))",
            name="ck_student_badges_scope_shape",
        ),
        sa.ForeignKeyConstraint(
            ["badge_id", "badge_code", "award_scope"],
            ["public.badges.id", "public.badges.code", "public.badges.award_scope"],
            name="fk_student_badges_definition_code_scope",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["public.students.id"],
            name="fk_student_badges_student",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["learning_group_id"],
            ["public.learning_groups.id"],
            name="fk_student_badges_group",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "public.challenge_participants.challenge_id",
                "public.challenge_participants.student_id",
            ],
            name="fk_student_badges_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["triggering_settlement_id"],
            ["public.challenge_score_settlements.id"],
            name="fk_student_badges_settlement",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["triggering_settlement_id", "challenge_id"],
            [
                "public.challenge_score_settlements.id",
                "public.challenge_score_settlements.challenge_id",
            ],
            name="fk_student_badges_challenge_settlement",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_student_badges"),
        schema="public",
    )
    op.create_index(
        "uq_student_badges_challenge_award",
        "student_badges",
        ["badge_code", "student_id", "challenge_id"],
        unique=True,
        schema="public",
        postgresql_where=sa.text("award_scope = 'challenge'"),
    )
    op.create_index(
        "uq_student_badges_group_award",
        "student_badges",
        ["badge_code", "student_id", "learning_group_id"],
        unique=True,
        schema="public",
        postgresql_where=sa.text("award_scope = 'learning_group'"),
    )
    op.create_index(
        "ix_student_badges_student_group_awarded",
        "student_badges",
        ["student_id", "learning_group_id", "awarded_at"],
        schema="public",
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_badges_reject_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is immutable', TG_TABLE_NAME USING ERRCODE = '55000';
        END;
        $$;
        CREATE TRIGGER trg_badges_immutable
        BEFORE UPDATE OR DELETE ON public.badges
        FOR EACH ROW EXECUTE FUNCTION public.dc_badges_reject_mutation();
        CREATE TRIGGER trg_student_badges_immutable
        BEFORE UPDATE OR DELETE ON public.student_badges
        FOR EACH ROW EXECUTE FUNCTION public.dc_badges_reject_mutation()
        """
    )
    op.execute(
        "ALTER TABLE public.badges ENABLE ROW LEVEL SECURITY; "
        "ALTER TABLE public.student_badges ENABLE ROW LEVEL SECURITY; "
        "REVOKE ALL ON TABLE public.badges, public.student_badges "
        "FROM PUBLIC, anon, authenticated"
    )
    op.execute(
        """
        INSERT INTO public.badges (code, definition_version, display_name, award_scope)
        VALUES
            ('daily_star', 'v1', 'Daily Star', 'challenge'),
            ('maths_explorer', 'v1', 'Maths Explorer', 'learning_group')
        ON CONFLICT (code, definition_version) DO NOTHING;
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM public.badges
                WHERE code = 'daily_star' AND definition_version = 'v1'
                  AND display_name = 'Daily Star' AND award_scope = 'challenge'
            ) OR NOT EXISTS (
                SELECT 1 FROM public.badges
                WHERE code = 'maths_explorer' AND definition_version = 'v1'
                  AND display_name = 'Maths Explorer' AND award_scope = 'learning_group'
            ) THEN
                RAISE EXCEPTION 'Approved badge definition mismatch'
                    USING ERRCODE = '23514';
            END IF;
        END;
        $$
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER trg_student_badges_immutable ON public.student_badges; "
        "DROP TRIGGER trg_badges_immutable ON public.badges; "
        "DROP FUNCTION public.dc_badges_reject_mutation()"
    )
    op.drop_index(
        "ix_student_badges_student_group_awarded",
        table_name="student_badges",
        schema="public",
    )
    op.drop_index(
        "uq_student_badges_group_award",
        table_name="student_badges",
        schema="public",
    )
    op.drop_index(
        "uq_student_badges_challenge_award",
        table_name="student_badges",
        schema="public",
    )
    op.drop_table("student_badges", schema="public")
    op.drop_table("badges", schema="public")
