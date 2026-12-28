"""Persist validated immutable poll association on inbound receipts.

Revision ID: 0018_inbound_poll_association
Revises: 0017_scoring_ledger
"""

import sqlalchemy as sa

from alembic import op

revision = "0018_inbound_poll_association"
down_revision = "0017_scoring_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "messaging_inbound_updates",
        sa.Column("provider_poll_association_id", sa.Uuid(), nullable=True),
        schema="public",
    )
    op.create_foreign_key(
        "fk_messaging_inbound_updates_poll_association",
        "messaging_inbound_updates",
        "provider_poll_associations",
        ["provider_poll_association_id"],
        ["id"],
        source_schema="public",
        referent_schema="public",
        ondelete="RESTRICT",
        onupdate="RESTRICT",
    )
    op.create_index(
        "ix_messaging_inbound_updates_poll_association",
        "messaging_inbound_updates",
        ["provider_poll_association_id"],
        schema="public",
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_messaging_inbound_updates_poll_association_guard()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE association_row public.provider_poll_associations%ROWTYPE;
        BEGIN
            IF TG_OP = 'UPDATE'
               AND OLD.provider_poll_association_id IS NOT NULL
               AND NEW.provider_poll_association_id IS DISTINCT FROM
                   OLD.provider_poll_association_id THEN
                RAISE EXCEPTION 'Validated poll association is immutable'
                    USING ERRCODE = '55000';
            END IF;

            IF NEW.provider_poll_association_id IS NOT NULL THEN
                SELECT a.* INTO association_row
                FROM public.provider_poll_associations AS a
                JOIN public.message_outbox AS o
                  ON o.id = a.publication_outbox_id
                WHERE a.id = NEW.provider_poll_association_id
                  AND a.provider = NEW.provider
                  AND a.provider_account_id = NEW.provider_account_id
                  AND o.event_type = 'challenge_published'
                  AND o.delivery_status = 'sent';
                IF NOT FOUND OR NEW.event_kind <> 'poll_answer' THEN
                    RAISE EXCEPTION 'Poll association does not match a sent publication'
                        USING ERRCODE = '23514';
                END IF;
                IF (TG_OP = 'INSERT' OR
                    (TG_OP = 'UPDATE' AND OLD.provider_poll_association_id IS NULL))
                   AND (NEW.normalized_payload IS NULL OR
                        NEW.normalized_payload ->> 'poll_id' IS DISTINCT FROM
                        association_row.provider_poll_id) THEN
                    RAISE EXCEPTION
                        'Poll association does not match retained routing evidence'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_messaging_inbound_updates_poll_association_guard
        BEFORE INSERT OR UPDATE ON public.messaging_inbound_updates
        FOR EACH ROW EXECUTE FUNCTION
            public.dc_messaging_inbound_updates_poll_association_guard()
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER trg_messaging_inbound_updates_poll_association_guard "
        "ON public.messaging_inbound_updates; "
        "DROP FUNCTION "
        "public.dc_messaging_inbound_updates_poll_association_guard()"
    )
    op.drop_index(
        "ix_messaging_inbound_updates_poll_association",
        table_name="messaging_inbound_updates",
        schema="public",
    )
    op.drop_constraint(
        "fk_messaging_inbound_updates_poll_association",
        "messaging_inbound_updates",
        type_="foreignkey",
        schema="public",
    )
    op.drop_column(
        "messaging_inbound_updates", "provider_poll_association_id", schema="public"
    )
