"""Persist current challenge responses and append-only history.

Revision ID: 0016_challenge_responses_history
Revises: 0015_provider_poll_associations
"""

import sqlalchemy as sa

from alembic import op

revision = "0016_challenge_responses_history"
down_revision = "0015_provider_poll_associations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "challenge_responses",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("challenge_id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("selected_question_option_id", sa.Uuid(), nullable=True),
        sa.Column("selected_option_index", sa.SmallInteger(), nullable=True),
        sa.Column("last_inbound_update_id", sa.Uuid(), nullable=False),
        sa.Column("last_sequence_epoch", sa.Integer(), nullable=False),
        sa.Column("last_provider_sequence", sa.BigInteger(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('answered', 'retracted')",
            name="ck_challenge_responses_status",
        ),
        sa.CheckConstraint(
            "(status = 'answered' AND selected_question_option_id IS NOT NULL "
            "AND selected_option_index IS NOT NULL) OR "
            "(status = 'retracted' AND selected_question_option_id IS NULL "
            "AND selected_option_index IS NULL)",
            name="ck_challenge_responses_selection",
        ),
        sa.CheckConstraint(
            "selected_option_index IS NULL OR selected_option_index BETWEEN 0 AND 11",
            name="ck_challenge_responses_option_index",
        ),
        sa.CheckConstraint(
            "last_sequence_epoch >= 0 AND last_provider_sequence >= 0",
            name="ck_challenge_responses_sequence",
        ),
        sa.ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "challenge_participants.challenge_id",
                "challenge_participants.student_id",
            ],
            name="fk_challenge_responses_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["last_inbound_update_id"],
            ["messaging_inbound_updates.id"],
            name="fk_challenge_responses_last_inbound_update",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["selected_question_option_id"],
            ["question_options.id"],
            name="fk_challenge_responses_question_option",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_challenge_responses"),
        sa.UniqueConstraint(
            "challenge_id", "student_id", name="uq_challenge_responses_participant"
        ),
        sa.UniqueConstraint(
            "id",
            "challenge_id",
            "student_id",
            name="uq_challenge_responses_id_participant",
        ),
        sa.UniqueConstraint(
            "last_inbound_update_id",
            name="uq_challenge_responses_last_inbound_update",
        ),
    )
    op.create_index(
        "ix_challenge_responses_student_challenge",
        "challenge_responses",
        ["student_id", "challenge_id"],
    )
    op.create_index(
        "ix_challenge_responses_answered_challenge",
        "challenge_responses",
        ["challenge_id", "student_id"],
        postgresql_where=sa.text("status = 'answered'"),
    )
    op.execute(
        "ALTER TABLE public.challenge_responses ENABLE ROW LEVEL SECURITY; "
        "REVOKE ALL ON TABLE public.challenge_responses "
        "FROM PUBLIC, anon, authenticated"
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_challenge_responses_set_updated_at()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at := clock_timestamp();
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_challenge_responses_updated_at
        BEFORE UPDATE ON public.challenge_responses
        FOR EACH ROW EXECUTE FUNCTION public.dc_challenge_responses_set_updated_at()
        """
    )

    op.create_table(
        "challenge_response_history",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("challenge_response_id", sa.Uuid(), nullable=False),
        sa.Column("challenge_id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("inbound_update_id", sa.Uuid(), nullable=False),
        sa.Column("external_identity_id", sa.Uuid(), nullable=False),
        sa.Column("provider_poll_association_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("selected_option_index", sa.SmallInteger(), nullable=True),
        sa.Column("selected_question_option_id", sa.Uuid(), nullable=True),
        sa.Column("sequence_epoch", sa.Integer(), nullable=False),
        sa.Column("provider_sequence", sa.BigInteger(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action IN ('answered', 'retracted')",
            name="ck_challenge_response_history_action",
        ),
        sa.CheckConstraint(
            "(action = 'answered' AND selected_question_option_id IS NOT NULL "
            "AND selected_option_index IS NOT NULL) OR "
            "(action = 'retracted' AND selected_question_option_id IS NULL "
            "AND selected_option_index IS NULL)",
            name="ck_challenge_response_history_selection",
        ),
        sa.CheckConstraint(
            "selected_option_index IS NULL OR selected_option_index BETWEEN 0 AND 11",
            name="ck_challenge_response_history_option_index",
        ),
        sa.CheckConstraint(
            "sequence_epoch >= 0 AND provider_sequence >= 0",
            name="ck_challenge_response_history_sequence",
        ),
        sa.ForeignKeyConstraint(
            ["challenge_response_id", "challenge_id", "student_id"],
            [
                "challenge_responses.id",
                "challenge_responses.challenge_id",
                "challenge_responses.student_id",
            ],
            name="fk_challenge_response_history_response_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "challenge_participants.challenge_id",
                "challenge_participants.student_id",
            ],
            name="fk_challenge_response_history_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["inbound_update_id"],
            ["messaging_inbound_updates.id"],
            name="fk_challenge_response_history_inbound_update",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["external_identity_id"],
            ["student_external_identities.id"],
            name="fk_challenge_response_history_external_identity",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["provider_poll_association_id"],
            ["provider_poll_associations.id"],
            name="fk_challenge_response_history_poll_association",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["selected_question_option_id"],
            ["question_options.id"],
            name="fk_challenge_response_history_question_option",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_challenge_response_history"),
        sa.UniqueConstraint(
            "inbound_update_id", name="uq_challenge_response_history_inbound_update"
        ),
        sa.UniqueConstraint(
            "challenge_id",
            "student_id",
            "sequence_epoch",
            "provider_sequence",
            name="uq_challenge_response_history_sequence",
        ),
    )
    op.create_index(
        "ix_challenge_response_history_participant_time",
        "challenge_response_history",
        ["challenge_id", "student_id", "recorded_at", "id"],
    )
    op.execute(
        "ALTER TABLE public.challenge_response_history ENABLE ROW LEVEL SECURITY; "
        "REVOKE ALL ON TABLE public.challenge_response_history "
        "FROM PUBLIC, anon, authenticated"
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_challenge_response_history_reject_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'challenge_response_history is append-only'
                USING ERRCODE = '55000';
        END;
        $$;
        CREATE TRIGGER trg_challenge_response_history_append_only
        BEFORE UPDATE OR DELETE ON public.challenge_response_history
        FOR EACH ROW
        EXECUTE FUNCTION public.dc_challenge_response_history_reject_mutation()
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER trg_challenge_response_history_append_only "
        "ON public.challenge_response_history; "
        "DROP FUNCTION public.dc_challenge_response_history_reject_mutation()"
    )
    op.drop_index(
        "ix_challenge_response_history_participant_time",
        table_name="challenge_response_history",
    )
    op.drop_table("challenge_response_history")
    op.execute(
        "DROP TRIGGER trg_challenge_responses_updated_at "
        "ON public.challenge_responses; "
        "DROP FUNCTION public.dc_challenge_responses_set_updated_at()"
    )
    op.drop_index(
        "ix_challenge_responses_answered_challenge", table_name="challenge_responses"
    )
    op.drop_index(
        "ix_challenge_responses_student_challenge", table_name="challenge_responses"
    )
    op.drop_table("challenge_responses")
