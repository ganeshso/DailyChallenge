"""Add canonical academic classes and minimal student records.

Revision ID: 0003_students_and_classes
Revises: 0002_user_profiles
"""

import sqlalchemy as sa

from alembic import op

revision = "0003_students_and_classes"
down_revision = "0002_user_profiles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "academic_classes",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("grade_level", sa.SmallInteger(), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name="pk_academic_classes"),
        sa.UniqueConstraint("grade_level", name="uq_academic_classes_grade_level"),
        sa.CheckConstraint(
            "grade_level BETWEEN 1 AND 12", name="ck_academic_classes_grade_level"
        ),
        sa.CheckConstraint(
            "status IN ('active', 'inactive')", name="ck_academic_classes_status"
        ),
        schema="public",
    )
    op.execute("ALTER TABLE public.academic_classes ENABLE ROW LEVEL SECURITY")
    op.execute("INSERT INTO public.academic_classes (grade_level) VALUES (3), (4), (5)")

    op.create_table(
        "students",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("user_profile_id", sa.Uuid(), nullable=True),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("academic_class_id", sa.Uuid(), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name="pk_students"),
        sa.UniqueConstraint("user_profile_id", name="uq_students_user_profile_id"),
        sa.ForeignKeyConstraint(
            ["user_profile_id"],
            ["public.user_profiles.id"],
            name="fk_students_user_profile",
            ondelete="SET NULL",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["academic_class_id"],
            ["public.academic_classes.id"],
            name="fk_students_academic_class",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint(
            "btrim(display_name) <> ''", name="ck_students_display_name"
        ),
        sa.CheckConstraint(
            "status IN ('active', 'inactive')", name="ck_students_status"
        ),
        schema="public",
    )
    op.create_index(
        "ix_students_academic_class_status",
        "students",
        ["academic_class_id", "status"],
        schema="public",
    )
    op.execute("ALTER TABLE public.students ENABLE ROW LEVEL SECURITY")
    op.execute("""
        REVOKE ALL ON public.academic_classes, public.students
        FROM PUBLIC, anon, authenticated
    """)
    op.execute("""
        CREATE FUNCTION public.dc_students_classes_update_audit_fields() RETURNS trigger
        LANGUAGE plpgsql AS $$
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
        ("academic_classes", "trg_academic_classes_update_audit"),
        ("students", "trg_students_update_audit"),
    ):
        op.execute(f"""
            CREATE TRIGGER {trigger}
            BEFORE UPDATE ON public.{table}
            FOR EACH ROW EXECUTE FUNCTION
                public.dc_students_classes_update_audit_fields()
        """)


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_students_update_audit ON public.students")
    op.execute(
        "DROP TRIGGER trg_academic_classes_update_audit ON public.academic_classes"
    )
    op.drop_index(
        "ix_students_academic_class_status", table_name="students", schema="public"
    )
    op.drop_table("students", schema="public")
    op.drop_table("academic_classes", schema="public")
    op.execute("DROP FUNCTION public.dc_students_classes_update_audit_fields()")
