"""Add per-student private message intents to the transactional outbox."""

import sqlalchemy as sa

from alembic import op

revision = "0025_private_message_outbox"
down_revision = "0024_poll_assoc_guard"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("message_outbox", sa.Column("student_id", sa.Uuid()), schema="public")
    op.add_column(
        "message_outbox", sa.Column("finalization_id", sa.Uuid()), schema="public"
    )
    op.drop_constraint(
        "uq_message_outbox_challenge_event",
        "message_outbox",
        schema="public",
        type_="unique",
    )
    for name in (
        "ck_message_outbox_event_type",
        "ck_message_outbox_final_group_association",
    ):
        op.drop_constraint(name, "message_outbox", schema="public", type_="check")
    op.create_check_constraint(
        "ck_message_outbox_event_type",
        "message_outbox",
        "event_type IN ('challenge_published', 'threshold_reached', "
        "'challenge_closed', "
        "'participation_threshold_reached', 'final_group_explanation', "
        "'private_incorrect_explanation', 'private_correct_congratulations')",
        schema="public",
    )
    op.create_check_constraint(
        "ck_message_outbox_final_group_association",
        "message_outbox",
        "(event_type IN ('final_group_explanation', "
        "'private_incorrect_explanation', "
        "'private_correct_congratulations') AND "
        "provider_poll_association_id IS NOT NULL) OR "
        "(event_type NOT IN ('final_group_explanation', "
        "'private_incorrect_explanation', "
        "'private_correct_congratulations') AND provider_poll_association_id IS NULL)",
        schema="public",
    )
    op.create_check_constraint(
        "ck_message_outbox_group_recipient_shape",
        "message_outbox",
        "event_type <> 'final_group_explanation' OR "
        "(student_id IS NULL AND finalization_id IS NULL)",
        schema="public",
    )
    op.create_check_constraint(
        "ck_message_outbox_recipient_shape",
        "message_outbox",
        "(event_type = 'private_incorrect_explanation' AND student_id IS NOT NULL "
        "AND finalization_id IS NOT NULL) OR "
        "(event_type = 'private_correct_congratulations' "
        "AND student_id IS NOT NULL AND finalization_id IS NOT NULL) OR "
        "(event_type NOT IN ('private_incorrect_explanation', "
        "'private_correct_congratulations') "
        "AND student_id IS NULL AND finalization_id IS NULL)",
        schema="public",
    )
    op.create_check_constraint(
        "ck_message_outbox_private_payload",
        "message_outbox",
        "event_type NOT IN ('private_incorrect_explanation', "
        "'private_correct_congratulations') OR ("
        "payload - ARRAY['challenge_id', 'student_id', 'history_id', 'identity_id', "
        "'provider_poll_association_id', 'text', 'idempotency_key'] = '{}'::jsonb AND "
        "payload ?& ARRAY['challenge_id', 'student_id', 'history_id', 'identity_id', "
        "'provider_poll_association_id', 'text', 'idempotency_key'] AND "
        "payload->>'text' IS NOT NULL AND "
        "length(btrim(payload->>'text', ' ' || chr(9) || chr(10) || chr(11) || chr(12) "
        "|| chr(13))) BETWEEN 1 AND 4096)",
        schema="public",
    )
    op.create_foreign_key(
        "fk_message_outbox_private_participant",
        "message_outbox",
        "challenge_participants",
        ["challenge_id", "student_id"],
        ["challenge_id", "student_id"],
        source_schema="public",
        referent_schema="public",
        ondelete="RESTRICT",
        onupdate="RESTRICT",
    )
    op.create_foreign_key(
        "fk_message_outbox_finalization_participant",
        "message_outbox",
        "challenge_response_finalizations",
        ["finalization_id", "challenge_id", "student_id"],
        ["id", "challenge_id", "student_id"],
        source_schema="public",
        referent_schema="public",
        ondelete="RESTRICT",
        onupdate="RESTRICT",
    )
    op.create_index(
        "uq_message_outbox_group_challenge_event",
        "message_outbox",
        ["challenge_id", "event_type"],
        unique=True,
        schema="public",
        postgresql_where=sa.text("student_id IS NULL"),
    )
    op.create_index(
        "uq_message_outbox_private_challenge_student_event",
        "message_outbox",
        ["challenge_id", "student_id", "event_type"],
        unique=True,
        schema="public",
        postgresql_where=sa.text("student_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_message_outbox_private_challenge_student_event",
        table_name="message_outbox",
        schema="public",
    )
    op.drop_index(
        "uq_message_outbox_group_challenge_event",
        table_name="message_outbox",
        schema="public",
    )
    op.drop_constraint(
        "fk_message_outbox_finalization_participant",
        "message_outbox",
        schema="public",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_message_outbox_private_participant",
        "message_outbox",
        schema="public",
        type_="foreignkey",
    )
    for name in (
        "ck_message_outbox_private_payload",
        "ck_message_outbox_recipient_shape",
        "ck_message_outbox_group_recipient_shape",
    ):
        op.drop_constraint(name, "message_outbox", schema="public", type_="check")
    op.drop_constraint(
        "ck_message_outbox_final_group_association",
        "message_outbox",
        schema="public",
        type_="check",
    )
    op.drop_constraint(
        "ck_message_outbox_event_type", "message_outbox", schema="public", type_="check"
    )
    op.create_check_constraint(
        "ck_message_outbox_event_type",
        "message_outbox",
        "event_type IN ('challenge_published', 'threshold_reached', "
        "'challenge_closed', 'participation_threshold_reached', "
        "'final_group_explanation')",
        schema="public",
    )
    op.create_check_constraint(
        "ck_message_outbox_final_group_association",
        "message_outbox",
        "(event_type = 'final_group_explanation' AND "
        "provider_poll_association_id IS NOT NULL) OR "
        "(event_type <> 'final_group_explanation' AND "
        "provider_poll_association_id IS NULL)",
        schema="public",
    )
    op.create_unique_constraint(
        "uq_message_outbox_challenge_event",
        "message_outbox",
        ["challenge_id", "event_type"],
        schema="public",
    )
    op.drop_column("message_outbox", "finalization_id", schema="public")
    op.drop_column("message_outbox", "student_id", schema="public")
