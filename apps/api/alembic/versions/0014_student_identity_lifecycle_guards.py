"""Make identity and proof lifecycle transitions one-way.

Revision ID: 0014_student_identity_lifecycle_guards
Revises: 0013_student_identity_linking
"""

from alembic import op

revision = "0014_identity_lifecycle"
down_revision = "0013_student_identity_linking"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION public.dc_student_external_identities_lifecycle()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.student_id IS DISTINCT FROM OLD.student_id
               OR NEW.provider IS DISTINCT FROM OLD.provider
               OR NEW.provider_account_id IS DISTINCT FROM OLD.provider_account_id
               OR NEW.provider_user_id IS DISTINCT FROM OLD.provider_user_id
               OR NEW.verified_at IS DISTINCT FROM OLD.verified_at
               OR NEW.created_at IS DISTINCT FROM OLD.created_at
               OR OLD.status <> 'active'
               OR NEW.status <> 'revoked' THEN
                RAISE EXCEPTION 'External identity lifecycle is immutable';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_student_external_identities_lifecycle
        BEFORE UPDATE ON public.student_external_identities
        FOR EACH ROW EXECUTE FUNCTION public.dc_student_external_identities_lifecycle();
        CREATE FUNCTION public.dc_student_identity_link_requests_lifecycle()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.student_id IS DISTINCT FROM OLD.student_id
               OR NEW.provider IS DISTINCT FROM OLD.provider
               OR NEW.provider_account_id IS DISTINCT FROM OLD.provider_account_id
               OR NEW.credential_digest IS DISTINCT FROM OLD.credential_digest
               OR NEW.credential_key_version IS DISTINCT FROM OLD.credential_key_version
               OR NEW.issued_by_user_profile_id IS DISTINCT FROM
                  OLD.issued_by_user_profile_id
               OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
               OR NEW.created_at IS DISTINCT FROM OLD.created_at
               OR OLD.status <> 'pending'
               OR NEW.status NOT IN
                  ('pending', 'consumed', 'revoked', 'expired', 'locked')
               OR NEW.attempt_count < OLD.attempt_count THEN
                RAISE EXCEPTION 'Identity link request lifecycle is immutable';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_student_identity_link_requests_lifecycle
        BEFORE UPDATE ON public.student_identity_link_requests
        FOR EACH ROW EXECUTE FUNCTION
        public.dc_student_identity_link_requests_lifecycle();
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_student_identity_link_requests_lifecycle "
        "ON public.student_identity_link_requests"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS public.dc_student_identity_link_requests_lifecycle()"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_student_external_identities_lifecycle "
        "ON public.student_external_identities"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS public.dc_student_external_identities_lifecycle()"
    )
