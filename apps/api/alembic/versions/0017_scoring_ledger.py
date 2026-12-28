"""Persist immutable challenge settlement and point ledger evidence.

Revision ID: 0017_scoring_ledger
Revises: 0016_challenge_responses_history
"""

import sqlalchemy as sa

from alembic import op

revision = "0017_scoring_ledger"
down_revision = "0016_challenge_responses_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "challenge_score_settlements",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("challenge_id", sa.Uuid(), nullable=False),
        sa.Column("provider_poll_association_id", sa.Uuid(), nullable=False),
        sa.Column(
            "policy_version",
            sa.Text(),
            server_default=sa.text("'scoring-v1'"),
            nullable=False,
        ),
        sa.Column("closes_at_snapshot", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at_snapshot", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_cutoff", sa.DateTime(timezone=True), nullable=False),
        sa.Column("participant_count", sa.Integer(), nullable=False),
        sa.Column("answered_count", sa.Integer(), nullable=False),
        sa.Column("correct_count", sa.Integer(), nullable=False),
        sa.Column("settled_by_user_profile_id", sa.Uuid(), nullable=False),
        sa.Column(
            "settled_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(btrim(policy_version)) > 0",
            name="ck_challenge_score_settlements_policy",
        ),
        sa.CheckConstraint(
            "effective_cutoff = LEAST(closes_at_snapshot, closed_at_snapshot)",
            name="ck_challenge_score_settlements_cutoff",
        ),
        sa.CheckConstraint(
            "participant_count > 0 AND answered_count >= 0 AND correct_count >= 0 "
            "AND correct_count <= answered_count "
            "AND answered_count <= participant_count",
            name="ck_challenge_score_settlements_counts",
        ),
        sa.ForeignKeyConstraint(
            ["challenge_id"],
            ["challenges.id"],
            name="fk_challenge_score_settlements_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["provider_poll_association_id"],
            ["provider_poll_associations.id"],
            name="fk_challenge_score_settlements_poll_association",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["settled_by_user_profile_id"],
            ["user_profiles.id"],
            name="fk_challenge_score_settlements_actor",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_challenge_score_settlements"),
        sa.UniqueConstraint(
            "challenge_id", name="uq_challenge_score_settlements_challenge"
        ),
        sa.UniqueConstraint(
            "id", "challenge_id", name="uq_challenge_score_settlements_id_challenge"
        ),
        schema="public",
    )
    op.create_index(
        "ix_challenge_score_settlements_poll_association",
        "challenge_score_settlements",
        ["provider_poll_association_id"],
        schema="public",
    )
    op.create_table(
        "point_transactions",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("settlement_id", sa.Uuid(), nullable=False),
        sa.Column("challenge_id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("final_response_id", sa.Uuid(), nullable=True),
        sa.Column("final_response_history_id", sa.Uuid(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("points", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "outcome IN ('correct', 'incorrect', 'retracted', 'unanswered')",
            name="ck_point_transactions_outcome",
        ),
        sa.CheckConstraint("points >= 0", name="ck_point_transactions_points"),
        sa.CheckConstraint(
            "((outcome IN ('correct', 'incorrect', 'retracted') AND "
            "final_response_id IS NOT NULL AND final_response_history_id IS NOT NULL) "
            "OR (outcome = 'unanswered' AND final_response_id IS NULL "
            "AND final_response_history_id IS NULL))",
            name="ck_point_transactions_outcome_evidence",
        ),
        sa.ForeignKeyConstraint(
            ["settlement_id", "challenge_id"],
            [
                "challenge_score_settlements.id",
                "challenge_score_settlements.challenge_id",
            ],
            name="fk_point_transactions_settlement_challenge",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "challenge_participants.challenge_id",
                "challenge_participants.student_id",
            ],
            name="fk_point_transactions_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["final_response_id", "challenge_id", "student_id"],
            [
                "challenge_responses.id",
                "challenge_responses.challenge_id",
                "challenge_responses.student_id",
            ],
            name="fk_point_transactions_final_response",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["final_response_history_id"],
            ["challenge_response_history.id"],
            name="fk_point_transactions_final_history",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_point_transactions"),
        sa.UniqueConstraint(
            "settlement_id",
            "student_id",
            name="uq_point_transactions_settlement_student",
        ),
        schema="public",
    )
    op.create_index(
        "ix_point_transactions_student_settlement",
        "point_transactions",
        ["student_id", "settlement_id"],
        schema="public",
    )
    op.create_index(
        "ix_point_transactions_challenge_student",
        "point_transactions",
        ["challenge_id", "student_id"],
        schema="public",
    )
    op.execute(
        "ALTER TABLE public.challenge_score_settlements ENABLE ROW LEVEL SECURITY; "
        "ALTER TABLE public.point_transactions ENABLE ROW LEVEL SECURITY; "
        "REVOKE ALL ON TABLE public.challenge_score_settlements, "
        "public.point_transactions "
        "FROM PUBLIC, anon, authenticated"
    )
    op.execute("""
        CREATE FUNCTION public.dc_scoring_ledger_reject_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is immutable', TG_TABLE_NAME USING ERRCODE = '55000';
        END;
        $$;
        CREATE TRIGGER trg_challenge_score_settlements_immutable
        BEFORE UPDATE OR DELETE ON public.challenge_score_settlements
        FOR EACH ROW EXECUTE FUNCTION public.dc_scoring_ledger_reject_mutation();
        CREATE TRIGGER trg_point_transactions_immutable
        BEFORE UPDATE OR DELETE ON public.point_transactions
        FOR EACH ROW EXECUTE FUNCTION public.dc_scoring_ledger_reject_mutation()
    """)


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER trg_point_transactions_immutable ON public.point_transactions; "
        "DROP TRIGGER trg_challenge_score_settlements_immutable "
        "ON public.challenge_score_settlements; "
        "DROP FUNCTION public.dc_scoring_ledger_reject_mutation()"
    )
    op.drop_index(
        "ix_point_transactions_challenge_student",
        table_name="point_transactions",
        schema="public",
    )
    op.drop_index(
        "ix_point_transactions_student_settlement",
        table_name="point_transactions",
        schema="public",
    )
    op.drop_table("point_transactions", schema="public")
    op.drop_index(
        "ix_challenge_score_settlements_poll_association",
        table_name="challenge_score_settlements",
        schema="public",
    )
    op.drop_table("challenge_score_settlements", schema="public")
