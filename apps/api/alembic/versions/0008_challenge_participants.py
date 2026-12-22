"""Persist immutable eligible student snapshots for challenges.

Revision ID: 0008_challenge_participants
Revises: 0007_challenges
"""

import sqlalchemy as sa

from alembic import op

revision = "0008_challenge_participants"
down_revision = "0007_challenges"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "challenge_participants",
        sa.Column("challenge_id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("display_name_snapshot", sa.String(120), nullable=False),
        sa.Column("grade_level_snapshot", sa.SmallInteger(), nullable=False),
        sa.Column(
            "snapshot_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint(
            "challenge_id", "student_id", name="pk_challenge_participants"
        ),
        sa.ForeignKeyConstraint(
            ["challenge_id"],
            ["public.challenges.id"],
            name="fk_challenge_participants_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["public.students.id"],
            name="fk_challenge_participants_student",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint(
            "btrim(display_name_snapshot) <> ''",
            name="ck_challenge_participants_name_nonblank",
        ),
        sa.CheckConstraint(
            "grade_level_snapshot BETWEEN 1 AND 12",
            name="ck_challenge_participants_grade_range",
        ),
        schema="public",
    )
    op.create_index(
        "ix_challenge_participants_student_challenge",
        "challenge_participants",
        ["student_id", "challenge_id"],
        schema="public",
    )
    op.execute("ALTER TABLE public.challenge_participants ENABLE ROW LEVEL SECURITY")
    op.execute(
        "REVOKE ALL ON public.challenge_participants FROM PUBLIC, anon, authenticated"
    )
    op.execute("""
        CREATE FUNCTION public.dc_challenge_participant_guard()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE parent_status text;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'Challenge participant snapshots are immutable';
            END IF;
            SELECT status INTO parent_status
            FROM public.challenges WHERE id = NEW.challenge_id FOR UPDATE;
            IF parent_status IS DISTINCT FROM 'draft' THEN
                RAISE EXCEPTION 'Participants can only be added to draft challenges';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER trg_challenge_participants_immutable
        BEFORE INSERT OR UPDATE OR DELETE ON public.challenge_participants
        FOR EACH ROW EXECUTE FUNCTION public.dc_challenge_participant_guard()
    """)
    op.execute("""
        CREATE FUNCTION public.dc_challenge_participant_seal_check()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM public.challenges
                WHERE id = NEW.challenge_id AND status = 'published'
            ) THEN
                RAISE EXCEPTION 'Challenge participant snapshot requires publication';
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER trg_challenge_participants_sealed
        AFTER INSERT ON public.challenge_participants
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION public.dc_challenge_participant_seal_check()
    """)
    op.execute("""
        CREATE FUNCTION public.dc_challenge_publication_snapshot_check()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.status <> 'published' AND NEW.status = 'published' AND
               NOT EXISTS (
                   SELECT 1 FROM public.challenge_participants
                   WHERE challenge_id = NEW.id
               ) THEN
                RAISE EXCEPTION 'Published challenges require a participant snapshot';
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER trg_challenges_require_participants
        AFTER UPDATE ON public.challenges
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION public.dc_challenge_publication_snapshot_check()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_challenges_require_participants ON public.challenges")
    op.execute("DROP FUNCTION public.dc_challenge_publication_snapshot_check()")
    op.execute(
        "DROP TRIGGER trg_challenge_participants_sealed "
        "ON public.challenge_participants"
    )
    op.execute("DROP FUNCTION public.dc_challenge_participant_seal_check()")
    op.execute(
        "DROP TRIGGER trg_challenge_participants_immutable "
        "ON public.challenge_participants"
    )
    op.execute("DROP FUNCTION public.dc_challenge_participant_guard()")
    op.drop_index(
        "ix_challenge_participants_student_challenge",
        table_name="challenge_participants",
        schema="public",
    )
    op.drop_table("challenge_participants", schema="public")
