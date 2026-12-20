"""Persist application profiles linked to Supabase Auth."""

import sqlalchemy as sa

from alembic import op

revision = "0002_user_profiles"
down_revision = "0001_empty_baseline"


def upgrade() -> None:
    op.create_table(
        "user_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("account_status", sa.Text(), nullable=False, server_default="active"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_user_profiles"),
        sa.ForeignKeyConstraint(
            ["id"],
            ["auth.users.id"],
            name="fk_user_profiles_auth_users",
            ondelete="CASCADE",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint(
            "btrim(display_name) <> ''", name="ck_user_profiles_display_name"
        ),
        sa.CheckConstraint(
            "account_status IN ('active', 'suspended', 'deactivated')",
            name="ck_user_profiles_account_status",
        ),
        schema="public",
    )
    op.execute("ALTER TABLE public.user_profiles ENABLE ROW LEVEL SECURITY")
    op.create_table(
        "user_profile_roles",
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(7), nullable=False),
        sa.PrimaryKeyConstraint("profile_id", "role", name="pk_user_profile_roles"),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["public.user_profiles.id"],
            name="fk_user_profile_roles_profile",
            ondelete="CASCADE",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint(
            "role IN ('admin', 'teacher')", name="ck_user_profile_roles_role"
        ),
        schema="public",
    )
    op.execute("ALTER TABLE public.user_profile_roles ENABLE ROW LEVEL SECURITY")
    # Supabase default grants can include TRUNCATE, which RLS does not cover.
    op.execute("""
        REVOKE ALL ON public.user_profiles, public.user_profile_roles
        FROM PUBLIC, anon, authenticated
    """)
    op.execute("""
        CREATE FUNCTION public.dc_user_profiles_update_audit_fields() RETURNS trigger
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
    op.execute("""
        CREATE TRIGGER trg_user_profiles_update_audit
        BEFORE UPDATE ON public.user_profiles
        FOR EACH ROW EXECUTE FUNCTION public.dc_user_profiles_update_audit_fields()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_user_profiles_update_audit ON public.user_profiles")
    op.drop_table("user_profile_roles", schema="public")
    op.drop_table("user_profiles", schema="public")
    op.execute("DROP FUNCTION public.dc_user_profiles_update_audit_fields()")
