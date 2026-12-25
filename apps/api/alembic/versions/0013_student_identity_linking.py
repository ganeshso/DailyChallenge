"""Persist verified provider identities and one-time link credentials.

Revision ID: 0013_student_identity_linking
Revises: 0012_messaging_inbound_updates
"""

import sqlalchemy as sa

from alembic import op

revision = "0013_student_identity_linking"
down_revision = "0012_messaging_inbound_updates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "student_external_identities",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("provider_account_id", sa.Text(), nullable=False),
        sa.Column("provider_user_id", sa.Text(), nullable=False),
        sa.Column(
            "status", sa.Text(), server_default=sa.text("'active'"), nullable=False
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by_user_profile_id", sa.Uuid()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_student_external_identities"),
        sa.UniqueConstraint(
            "id",
            "student_id",
            "provider",
            "provider_account_id",
            name="uq_student_external_identities_composite",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["students.id"],
            name="fk_student_external_identities_student",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["revoked_by_user_profile_id"],
            ["user_profiles.id"],
            name="fk_student_external_identities_revoked_by",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint(
            "length(btrim(provider)) > 0 AND "
            "length(btrim(provider_account_id)) > 0 AND "
            "provider_user_id ~ '^[1-9][0-9]{0,18}$'",
            name="ck_student_external_identities_provider_identity",
        ),
        sa.CheckConstraint(
            "(status = 'active' AND revoked_at IS NULL AND "
            "revoked_by_user_profile_id IS NULL) OR "
            "(status = 'revoked' AND revoked_at IS NOT NULL AND "
            "revoked_by_user_profile_id IS NOT NULL)",
            name="ck_student_external_identities_lifecycle",
        ),
    )
    op.create_index(
        "uq_student_external_identities_active_provider_user",
        "student_external_identities",
        ["provider", "provider_account_id", "provider_user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "uq_student_external_identities_active_student",
        "student_external_identities",
        ["provider", "provider_account_id", "student_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "ix_student_external_identities_student_status",
        "student_external_identities",
        ["student_id", "status"],
    )
    op.create_table(
        "student_identity_link_requests",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("provider_account_id", sa.Text(), nullable=False),
        sa.Column("credential_digest", sa.LargeBinary(), nullable=False),
        sa.Column("credential_key_version", sa.Text(), nullable=False),
        sa.Column(
            "status", sa.Text(), server_default=sa.text("'pending'"), nullable=False
        ),
        sa.Column("issued_by_user_profile_id", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("consumed_identity_id", sa.Uuid()),
        sa.Column("consumed_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by_user_profile_id", sa.Uuid()),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_student_identity_link_requests"),
        sa.UniqueConstraint(
            "credential_digest", name="uq_student_identity_link_requests_digest"
        ),
        sa.UniqueConstraint(
            "consumed_identity_id",
            name="uq_student_identity_link_requests_consumed_identity",
        ),
        sa.UniqueConstraint(
            "id",
            "student_id",
            "provider",
            "provider_account_id",
            name="uq_student_identity_link_requests_composite",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["students.id"],
            name="fk_student_identity_link_requests_student",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["issued_by_user_profile_id"],
            ["user_profiles.id"],
            name="fk_student_identity_link_requests_issued_by",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["revoked_by_user_profile_id"],
            ["user_profiles.id"],
            name="fk_student_identity_link_requests_revoked_by",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["consumed_identity_id", "student_id", "provider", "provider_account_id"],
            [
                "student_external_identities.id",
                "student_external_identities.student_id",
                "student_external_identities.provider",
                "student_external_identities.provider_account_id",
            ],
            name="fk_student_identity_link_requests_consumed_identity_scope",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.CheckConstraint(
            "length(btrim(provider)) > 0 AND length(btrim(provider_account_id)) > 0",
            name="ck_student_identity_link_requests_provider",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'consumed', 'revoked', 'expired', 'locked')",
            name="ck_student_identity_link_requests_status",
        ),
        sa.CheckConstraint(
            "attempt_count BETWEEN 0 AND 5",
            name="ck_student_identity_link_requests_attempt_count",
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name="ck_student_identity_link_requests_expiry"
        ),
        sa.CheckConstraint(
            "(status = 'consumed' AND consumed_identity_id IS NOT NULL AND "
            "consumed_at IS NOT NULL AND revoked_at IS NULL AND "
            "revoked_by_user_profile_id IS NULL) OR "
            "(status = 'revoked' AND consumed_identity_id IS NULL AND "
            "consumed_at IS NULL AND revoked_at IS NOT NULL AND "
            "revoked_by_user_profile_id IS NOT NULL) OR "
            "(status IN ('pending', 'expired', 'locked') AND "
            "consumed_identity_id IS NULL AND consumed_at IS NULL AND "
            "revoked_at IS NULL AND revoked_by_user_profile_id IS NULL)",
            name="ck_student_identity_link_requests_lifecycle",
        ),
    )
    op.create_index(
        "uq_student_identity_link_requests_pending_student",
        "student_identity_link_requests",
        ["provider", "provider_account_id", "student_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_student_identity_link_requests_expiry",
        "student_identity_link_requests",
        ["status", "expires_at"],
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_student_external_identities_guard_assignment()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtextextended(
                NEW.provider || ':' || NEW.provider_account_id || ':' ||
                NEW.provider_user_id, 0));
            IF EXISTS (
                SELECT 1 FROM public.student_external_identities e
                WHERE e.provider = NEW.provider
                  AND e.provider_account_id = NEW.provider_account_id
                  AND e.provider_user_id = NEW.provider_user_id
                  AND e.student_id <> NEW.student_id
            ) THEN
                RAISE EXCEPTION 'Provider identity cannot be reassigned';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_student_external_identities_guard_assignment
        BEFORE INSERT ON public.student_external_identities
        FOR EACH ROW EXECUTE FUNCTION
        public.dc_student_external_identities_guard_assignment();
        ALTER TABLE public.student_external_identities ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.student_identity_link_requests ENABLE ROW LEVEL SECURITY;
        REVOKE ALL ON TABLE public.student_external_identities,
        public.student_identity_link_requests
        FROM PUBLIC, anon, authenticated;
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_student_external_identities_guard_assignment "
        "ON public.student_external_identities"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS "
        "public.dc_student_external_identities_guard_assignment()"
    )
    op.drop_table("student_identity_link_requests")
    op.drop_table("student_external_identities")
