"""Allow the DC-79 provider-neutral participation encouragement event."""

from alembic import op

revision = "0022_participation_encouragement"
down_revision = "0021_response_finalization"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_message_outbox_event_type",
        "message_outbox",
        schema="public",
        type_="check",
    )
    op.create_check_constraint(
        "ck_message_outbox_event_type",
        "message_outbox",
        "event_type IN ('challenge_published', 'threshold_reached', "
        "'challenge_closed', 'participation_threshold_reached')",
        schema="public",
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM public.message_outbox
                WHERE event_type = 'participation_threshold_reached'
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade while DC-79 encouragement evidence exists';
            END IF;
        END;
        $$
        """
    )
    op.drop_constraint(
        "ck_message_outbox_event_type",
        "message_outbox",
        schema="public",
        type_="check",
    )
    op.create_check_constraint(
        "ck_message_outbox_event_type",
        "message_outbox",
        "event_type IN ('challenge_published', 'threshold_reached', "
        "'challenge_closed')",
        schema="public",
    )
