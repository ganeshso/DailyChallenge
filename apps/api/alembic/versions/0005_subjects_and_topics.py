"""Add subject and topic catalogs with grade applicability.

Revision ID: 0005_subjects_and_topics
Revises: 0004_groups_and_memberships
"""

import sqlalchemy as sa

from alembic import op

revision = "0005_subjects_and_topics"
down_revision = "0004_groups_and_memberships"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "subjects",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "status", sa.Text(), server_default=sa.text("'active'"), nullable=False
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
        sa.PrimaryKeyConstraint("id", name="pk_subjects"),
        sa.CheckConstraint("btrim(name) <> ''", name="ck_subjects_name"),
        sa.CheckConstraint(
            "status IN ('active', 'inactive')", name="ck_subjects_status"
        ),
        schema="public",
    )
    op.create_index(
        "uq_subjects_name_lower",
        "subjects",
        [sa.text("lower(name)")],
        unique=True,
        schema="public",
    )
    op.create_table(
        "topics",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "display_order", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "status", sa.Text(), server_default=sa.text("'active'"), nullable=False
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
        sa.PrimaryKeyConstraint("id", name="pk_topics"),
        sa.ForeignKeyConstraint(
            ["subject_id"],
            ["public.subjects.id"],
            name="fk_topics_subject",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint("btrim(name) <> ''", name="ck_topics_name"),
        sa.CheckConstraint("display_order >= 0", name="ck_topics_display_order"),
        sa.CheckConstraint("status IN ('active', 'inactive')", name="ck_topics_status"),
        schema="public",
    )
    op.create_index(
        "uq_topics_subject_name_lower",
        "topics",
        ["subject_id", sa.text("lower(name)")],
        unique=True,
        schema="public",
    )
    op.create_index(
        "ix_topics_subject_status_order",
        "topics",
        ["subject_id", "status", "display_order"],
        schema="public",
    )
    op.create_table(
        "topic_academic_classes",
        sa.Column("topic_id", sa.Uuid(), nullable=False),
        sa.Column("academic_class_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint(
            "topic_id", "academic_class_id", name="pk_topic_academic_classes"
        ),
        sa.ForeignKeyConstraint(
            ["topic_id"],
            ["public.topics.id"],
            name="fk_topic_academic_classes_topic",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["academic_class_id"],
            ["public.academic_classes.id"],
            name="fk_topic_academic_classes_academic_class",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        schema="public",
    )
    op.create_index(
        "ix_topic_academic_classes_academic_class_id",
        "topic_academic_classes",
        ["academic_class_id"],
        schema="public",
    )

    for table in ("subjects", "topics", "topic_academic_classes"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute("""
        REVOKE ALL ON public.subjects, public.topics, public.topic_academic_classes
        FROM PUBLIC, anon, authenticated
    """)
    op.execute("""
        CREATE FUNCTION public.dc_subjects_topics_update_audit_fields()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id OR
               NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'Identity and creation time are immutable';
            END IF;
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$
    """)
    for table, trigger in (
        ("subjects", "trg_subjects_update_audit"),
        ("topics", "trg_topics_update_audit"),
    ):
        op.execute(f"""
            CREATE TRIGGER {trigger}
            BEFORE UPDATE ON public.{table}
            FOR EACH ROW EXECUTE FUNCTION
                public.dc_subjects_topics_update_audit_fields()
        """)

    op.execute("""
        INSERT INTO public.subjects (name, status)
        VALUES ('Mathematics', 'active') ON CONFLICT DO NOTHING
    """)
    op.execute("""
        INSERT INTO public.topics (subject_id, name, display_order, status)
        SELECT s.id, seed.name, seed.display_order, 'active'
        FROM public.subjects AS s
        CROSS JOIN (VALUES
            ('Division', 1), ('Fractions', 2), ('Measurement', 3),
            ('Time', 4), ('Money', 5)
        ) AS seed(name, display_order)
        WHERE lower(s.name) = lower('Mathematics')
        ON CONFLICT DO NOTHING
    """)
    op.execute("""
        DO $$
        BEGIN
            IF (SELECT count(*) FROM public.academic_classes
                WHERE grade_level IN (3, 4, 5) AND status = 'active') <> 3 THEN
                RAISE EXCEPTION 'Active grade catalog entries 3, 4, and 5 are required';
            END IF;
        END;
        $$
    """)
    op.execute("""
        INSERT INTO public.topic_academic_classes (topic_id, academic_class_id)
        SELECT t.id, c.id
        FROM public.topics AS t
        JOIN public.subjects AS s ON s.id = t.subject_id
        CROSS JOIN public.academic_classes AS c
        WHERE lower(s.name) = lower('Mathematics')
          AND t.name IN ('Division', 'Fractions', 'Measurement', 'Time', 'Money')
          AND c.grade_level IN (3, 4, 5) AND c.status = 'active'
        ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_topics_update_audit ON public.topics")
    op.execute("DROP TRIGGER trg_subjects_update_audit ON public.subjects")
    op.drop_index(
        "ix_topic_academic_classes_academic_class_id",
        table_name="topic_academic_classes",
        schema="public",
    )
    op.drop_table("topic_academic_classes", schema="public")
    op.drop_index(
        "ix_topics_subject_status_order", table_name="topics", schema="public"
    )
    op.drop_index("uq_topics_subject_name_lower", table_name="topics", schema="public")
    op.drop_table("topics", schema="public")
    op.drop_index("uq_subjects_name_lower", table_name="subjects", schema="public")
    op.drop_table("subjects", schema="public")
    op.execute("DROP FUNCTION public.dc_subjects_topics_update_audit_fields()")
