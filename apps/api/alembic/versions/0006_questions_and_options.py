"""Add question-bank persistence and database-enforced lifecycle rules.

Revision ID: 0006_questions_and_options
Revises: 0005_subjects_and_topics
"""

import sqlalchemy as sa

from alembic import op

revision = "0006_questions_and_options"
down_revision = "0005_subjects_and_topics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "questions",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("topic_id", sa.Uuid(), nullable=False),
        sa.Column("academic_class_id", sa.Uuid(), nullable=False),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("difficulty", sa.Text(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column(
            "status", sa.Text(), server_default=sa.text("'draft'"), nullable=False
        ),
        sa.Column("created_by_user_profile_id", sa.Uuid(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_questions"),
        sa.ForeignKeyConstraint(
            ["topic_id"],
            ["public.topics.id"],
            name="fk_questions_topic",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["academic_class_id"],
            ["public.academic_classes.id"],
            name="fk_questions_academic_class",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_profile_id"],
            ["public.user_profiles.id"],
            name="fk_questions_author_profile",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint("btrim(question_text) <> ''", name="ck_questions_text"),
        sa.CheckConstraint(
            "difficulty IN ('easy', 'medium', 'hard')", name="ck_questions_difficulty"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'in_review', 'published', 'archived')",
            name="ck_questions_status",
        ),
        schema="public",
    )
    op.create_index(
        "ix_questions_topic_status_difficulty",
        "questions",
        ["topic_id", "status", "difficulty"],
        schema="public",
    )
    op.create_index(
        "ix_questions_class_status_difficulty",
        "questions",
        ["academic_class_id", "status", "difficulty"],
        schema="public",
    )
    op.create_table(
        "question_options",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("option_text", sa.Text(), nullable=False),
        sa.Column("display_order", sa.SmallInteger(), nullable=False),
        sa.Column(
            "is_correct", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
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
        sa.PrimaryKeyConstraint("id", name="pk_question_options"),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["public.questions.id"],
            name="fk_question_options_question",
            ondelete="CASCADE",
            onupdate="RESTRICT",
        ),
        sa.UniqueConstraint(
            "question_id", "display_order", name="uq_question_options_order"
        ),
        sa.CheckConstraint("btrim(option_text) <> ''", name="ck_question_options_text"),
        sa.CheckConstraint("display_order >= 1", name="ck_question_options_order"),
        schema="public",
    )
    op.create_index(
        "uq_question_options_one_correct",
        "question_options",
        ["question_id"],
        unique=True,
        postgresql_where=sa.text("is_correct IS TRUE"),
        schema="public",
    )

    for table in ("questions", "question_options"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute("""
        REVOKE ALL ON public.questions, public.question_options
        FROM PUBLIC, anon, authenticated
    """)

    op.execute("""
        CREATE FUNCTION public.dc_questions_lifecycle_audit()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.status <> 'draft' THEN
                    RAISE EXCEPTION 'Questions must be created as drafts';
                END IF;
                RETURN NEW;
            ELSIF TG_OP = 'DELETE' THEN
                IF OLD.status IN ('published', 'archived') THEN
                    RAISE EXCEPTION 'Published or archived questions cannot be deleted';
                END IF;
                RETURN OLD;
            END IF;

            IF NEW.id IS DISTINCT FROM OLD.id OR
               NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'Question identity and creation time are immutable';
            END IF;
            IF OLD.status = 'archived' THEN
                RAISE EXCEPTION 'Archived questions are immutable';
            END IF;
            IF OLD.status = 'published' THEN
                IF NEW.status <> 'archived' OR
                   NEW.topic_id IS DISTINCT FROM OLD.topic_id OR
                   NEW.academic_class_id IS DISTINCT FROM OLD.academic_class_id OR
                   NEW.question_text IS DISTINCT FROM OLD.question_text OR
                   NEW.difficulty IS DISTINCT FROM OLD.difficulty OR
                   NEW.explanation IS DISTINCT FROM OLD.explanation OR
                   NEW.created_by_user_profile_id IS DISTINCT FROM
                       OLD.created_by_user_profile_id THEN
                    RAISE EXCEPTION 'Published question content is immutable';
                END IF;
            ELSIF NEW.status IS DISTINCT FROM OLD.status AND NOT (
                (OLD.status = 'draft' AND NEW.status = 'in_review') OR
                (OLD.status = 'in_review' AND NEW.status IN ('draft', 'published'))
            ) THEN
                RAISE EXCEPTION 'Invalid question lifecycle transition';
            END IF;
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER trg_questions_lifecycle_audit
        BEFORE INSERT OR UPDATE OR DELETE ON public.questions
        FOR EACH ROW EXECUTE FUNCTION public.dc_questions_lifecycle_audit()
    """)
    op.execute("""
        CREATE FUNCTION public.dc_question_options_guard_audit()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE parent_status text; parent_id uuid;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF NEW.id IS DISTINCT FROM OLD.id OR
                   NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                    RAISE EXCEPTION 'Option identity and creation time are immutable';
                END IF;
                IF NEW.question_id IS DISTINCT FROM OLD.question_id THEN
                    RAISE EXCEPTION 'An option cannot change its question';
                END IF;
                parent_id := OLD.question_id;
            ELSIF TG_OP = 'DELETE' THEN
                parent_id := OLD.question_id;
            ELSE
                parent_id := NEW.question_id;
            END IF;

            SELECT status INTO parent_status FROM public.questions
            WHERE id = parent_id FOR UPDATE;
            IF NOT FOUND THEN
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                RETURN NEW;
            END IF;
            IF parent_status IN ('published', 'archived') THEN
                RAISE EXCEPTION
                    'Options for published or archived questions are immutable';
            END IF;
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            IF TG_OP = 'UPDATE' THEN NEW.updated_at := now(); END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER trg_question_options_guard_audit
        BEFORE INSERT OR UPDATE OR DELETE ON public.question_options
        FOR EACH ROW EXECUTE FUNCTION public.dc_question_options_guard_audit()
    """)
    op.execute("""
        CREATE FUNCTION public.dc_validate_question_option_set()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE target_id uuid; question_status text;
                option_count bigint; correct_count bigint;
        BEGIN
            IF TG_TABLE_NAME = 'questions' THEN
                IF TG_OP = 'DELETE' THEN target_id := OLD.id;
                ELSE target_id := NEW.id; END IF;
            ELSE
                IF TG_OP = 'DELETE' THEN target_id := OLD.question_id;
                ELSE target_id := NEW.question_id; END IF;
            END IF;

            SELECT status INTO question_status
            FROM public.questions WHERE id = target_id;
            IF NOT FOUND THEN RETURN NULL; END IF;
            IF question_status IN ('in_review', 'published', 'archived') THEN
                SELECT count(*), count(*) FILTER (WHERE is_correct)
                INTO option_count, correct_count
                FROM public.question_options WHERE question_id = target_id;
                IF option_count < 2 OR correct_count <> 1 THEN
                    RAISE EXCEPTION 'Invalid reviewed question option set';
                END IF;
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER trg_questions_option_set_check
        AFTER INSERT OR UPDATE ON public.questions
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION public.dc_validate_question_option_set()
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER trg_question_options_set_check
        AFTER INSERT OR UPDATE OR DELETE ON public.question_options
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION public.dc_validate_question_option_set()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_question_options_set_check ON public.question_options")
    op.execute("DROP TRIGGER trg_questions_option_set_check ON public.questions")
    op.execute(
        "DROP TRIGGER trg_question_options_guard_audit ON public.question_options"
    )
    op.execute("DROP TRIGGER trg_questions_lifecycle_audit ON public.questions")
    op.drop_index(
        "uq_question_options_one_correct",
        table_name="question_options",
        schema="public",
    )
    op.drop_table("question_options", schema="public")
    op.drop_index(
        "ix_questions_class_status_difficulty", table_name="questions", schema="public"
    )
    op.drop_index(
        "ix_questions_topic_status_difficulty", table_name="questions", schema="public"
    )
    op.drop_table("questions", schema="public")
    op.execute("DROP FUNCTION public.dc_validate_question_option_set()")
    op.execute("DROP FUNCTION public.dc_question_options_guard_audit()")
    op.execute("DROP FUNCTION public.dc_questions_lifecycle_audit()")
