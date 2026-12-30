"""Allow validated poll-state receipts to bind to original poll evidence."""

from alembic import op

revision = "0024_poll_assoc_guard"
down_revision = "0023_group_explanation_handoff"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION
            public.dc_messaging_inbound_updates_poll_association_guard()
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
                IF NOT FOUND OR NEW.event_kind NOT IN ('poll_answer', 'poll_state') THEN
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
        $$
        """
    )


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION
            public.dc_messaging_inbound_updates_poll_association_guard()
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
        $$
        """
    )
