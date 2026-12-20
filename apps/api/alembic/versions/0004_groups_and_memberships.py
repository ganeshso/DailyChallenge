"""Add learning groups and student memberships.

Revision ID: 0004_groups_and_memberships
Revises: 0003_students_and_classes
"""

import sqlalchemy as sa

from alembic import op

revision = "0004_groups_and_memberships"
down_revision = "0003_students_and_classes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "learning_groups",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("owner_user_profile_id", sa.Uuid(), nullable=False),
        sa.Column("academic_class_id", sa.Uuid(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_learning_groups"),
        sa.ForeignKeyConstraint(
            ["owner_user_profile_id"],
            ["public.user_profiles.id"],
            name="fk_learning_groups_owner_profile",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["academic_class_id"],
            ["public.academic_classes.id"],
            name="fk_learning_groups_academic_class",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint("btrim(name) <> ''", name="ck_learning_groups_name"),
        sa.CheckConstraint(
            "status IN ('active', 'inactive')", name="ck_learning_groups_status"
        ),
        schema="public",
    )
    op.create_index(
        "ix_learning_groups_owner_status",
        "learning_groups",
        ["owner_user_profile_id", "status"],
        schema="public",
    )
    op.create_index(
        "ix_learning_groups_academic_class_not_null",
        "learning_groups",
        ["academic_class_id"],
        schema="public",
        postgresql_where=sa.text("academic_class_id IS NOT NULL"),
    )
    op.execute("ALTER TABLE public.learning_groups ENABLE ROW LEVEL SECURITY")

    op.create_table(
        "group_memberships",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("learning_group_id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status", sa.Text(), server_default=sa.text("'active'"), nullable=False
        ),
        sa.Column(
            "joined_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_group_memberships"),
        sa.ForeignKeyConstraint(
            ["learning_group_id"],
            ["public.learning_groups.id"],
            name="fk_group_memberships_learning_group",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["public.students.id"],
            name="fk_group_memberships_student",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'inactive')", name="ck_group_memberships_status"
        ),
        sa.CheckConstraint(
            "(status = 'active' AND deactivated_at IS NULL) OR "
            "(status = 'inactive' AND deactivated_at IS NOT NULL)",
            name="ck_group_memberships_deactivation_state",
        ),
        sa.CheckConstraint(
            "deactivated_at IS NULL OR deactivated_at >= joined_at",
            name="ck_group_memberships_deactivation_order",
        ),
        schema="public",
    )
    op.create_index(
        "uq_group_memberships_active_group_student",
        "group_memberships",
        ["learning_group_id", "student_id"],
        unique=True,
        schema="public",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "ix_group_memberships_active_student",
        "group_memberships",
        ["student_id"],
        schema="public",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.execute("ALTER TABLE public.group_memberships ENABLE ROW LEVEL SECURITY")
    op.execute("""
        REVOKE ALL ON public.learning_groups, public.group_memberships
        FROM PUBLIC, anon, authenticated
    """)
    op.execute("""
        CREATE FUNCTION public.dc_groups_memberships_update_audit_fields()
        RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id OR
               NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'Identity and creation time are immutable';
            END IF;
            IF TG_TABLE_NAME = 'group_memberships' THEN
                IF NEW.joined_at IS DISTINCT FROM OLD.joined_at THEN
                    RAISE EXCEPTION 'Membership join time is immutable';
                END IF;
            END IF;
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$
    """)
    for table, trigger in (
        ("learning_groups", "trg_learning_groups_update_audit"),
        ("group_memberships", "trg_group_memberships_update_audit"),
    ):
        op.execute(f"""
            CREATE TRIGGER {trigger}
            BEFORE UPDATE ON public.{table}
            FOR EACH ROW EXECUTE FUNCTION
                public.dc_groups_memberships_update_audit_fields()
        """)


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER trg_group_memberships_update_audit ON public.group_memberships"
    )
    op.execute(
        "DROP TRIGGER trg_learning_groups_update_audit ON public.learning_groups"
    )
    op.drop_index(
        "ix_group_memberships_active_student",
        table_name="group_memberships",
        schema="public",
    )
    op.drop_index(
        "uq_group_memberships_active_group_student",
        table_name="group_memberships",
        schema="public",
    )
    op.drop_table("group_memberships", schema="public")
    op.drop_index(
        "ix_learning_groups_academic_class_not_null",
        table_name="learning_groups",
        schema="public",
    )
    op.drop_index(
        "ix_learning_groups_owner_status", table_name="learning_groups", schema="public"
    )
    op.drop_table("learning_groups", schema="public")
    op.execute("DROP FUNCTION public.dc_groups_memberships_update_audit_fields()")
