"""Add durable poll-reference integrity checks to existing outbox tables.

Revision ID: 0010_outbox_refs
Revises: 0009_message_outbox
"""

from alembic import op

revision = "0010_outbox_refs"
down_revision = "0009_message_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 0009 includes these checks for clean installations. This forward revision
    # also upgrades databases where 0009 was already applied before review.
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'public.message_outbox'::regclass
                  AND conname = 'ck_message_outbox_provider_reference_nonblank'
            ) THEN
                ALTER TABLE public.message_outbox
                ADD CONSTRAINT ck_message_outbox_provider_reference_nonblank
                CHECK (
                    provider_reference IS NULL OR
                    length(btrim(provider_reference)) > 0
                );
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'public.message_outbox'::regclass
                  AND conname = 'ck_message_outbox_published_sent_reference'
            ) THEN
                ALTER TABLE public.message_outbox
                ADD CONSTRAINT ck_message_outbox_published_sent_reference
                CHECK (
                    event_type <> 'challenge_published' OR
                    delivery_status <> 'sent' OR
                    (provider_reference IS NOT NULL AND
                     length(btrim(provider_reference)) > 0)
                );
            END IF;
        END;
        $$
    """)


def downgrade() -> None:
    # The checks are part of 0009 for clean installs. Retain them when
    # downgrading 0010 so the schema remains consistent at the 0009 head.
    pass
