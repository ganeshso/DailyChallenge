"""Persist immutable participation-v1 final response evidence.

Revision ID: 0021_frozen_response_finalization
Revises: 0020_challenge_settings
"""

import sqlalchemy as sa

from alembic import op

revision = "0021_response_finalization"
down_revision = "0020_challenge_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "challenge_response_history",
        sa.Column(
            "acceptance_disposition",
            sa.Text(),
            server_default=sa.text("'applied_current'"),
            nullable=False,
        ),
        schema="public",
    )
    op.create_check_constraint(
        "ck_challenge_response_history_acceptance_disposition",
        "challenge_response_history",
        "acceptance_disposition IN ('applied_current', 'stale_sequence')",
        schema="public",
    )
    op.drop_constraint(
        "uq_challenge_response_history_sequence",
        "challenge_response_history",
        schema="public",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_challenge_response_history_id_participant",
        "challenge_response_history",
        ["id", "challenge_id", "student_id"],
        schema="public",
    )
    op.create_index(
        "uq_challenge_response_history_applied_sequence",
        "challenge_response_history",
        ["challenge_id", "student_id", "sequence_epoch", "provider_sequence"],
        unique=True,
        postgresql_where=sa.text("acceptance_disposition = 'applied_current'"),
        schema="public",
    )
    op.create_table(
        "challenge_response_finalizations",
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("challenge_id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("first_valid_received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revision_deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "finalized_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("final_response_history_id", sa.Uuid(), nullable=True),
        sa.Column("lifecycle_policy_version", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "outcome IN ('answered', 'withdrawn', 'unanswered')",
            name="ck_challenge_response_finalizations_outcome",
        ),
        sa.CheckConstraint(
            "length(btrim(lifecycle_policy_version)) > 0",
            name="ck_challenge_response_finalizations_policy",
        ),
        sa.CheckConstraint(
            "((outcome = 'unanswered' AND first_valid_received_at IS NULL "
            "AND revision_deadline_at IS NULL AND final_response_history_id IS NULL) "
            "OR (outcome IN ('answered', 'withdrawn') "
            "AND first_valid_received_at IS NOT NULL "
            "AND revision_deadline_at IS NOT NULL "
            "AND final_response_history_id IS NOT NULL))",
            name="ck_challenge_response_finalizations_evidence_shape",
        ),
        sa.ForeignKeyConstraint(
            ["challenge_id", "student_id"],
            [
                "challenge_participants.challenge_id",
                "challenge_participants.student_id",
            ],
            name="fk_challenge_response_finalizations_participant",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["final_response_history_id", "challenge_id", "student_id"],
            [
                "challenge_response_history.id",
                "challenge_response_history.challenge_id",
                "challenge_response_history.student_id",
            ],
            name="fk_challenge_response_finalizations_history",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_challenge_response_finalizations"),
        sa.UniqueConstraint(
            "id",
            "challenge_id",
            "student_id",
            name="uq_challenge_response_finalizations_id_participant",
        ),
        sa.UniqueConstraint(
            "challenge_id",
            "student_id",
            name="uq_challenge_response_finalizations_participant",
        ),
        schema="public",
    )
    op.create_index(
        "ix_challenge_response_finalizations_student_challenge",
        "challenge_response_finalizations",
        ["student_id", "challenge_id"],
        schema="public",
    )
    op.execute(
        "ALTER TABLE public.challenge_response_finalizations "
        "ENABLE ROW LEVEL SECURITY; "
        "REVOKE ALL ON TABLE public.challenge_response_finalizations "
        "FROM PUBLIC, anon, authenticated"
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_challenge_response_finalizations_validate()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            challenge_row public.challenges%ROWTYPE;
            expected_anchor timestamptz;
            expected_deadline timestamptz;
            cutoff_at timestamptz;
            selected_history public.challenge_response_history%ROWTYPE;
            tied_count integer;
        BEGIN
            SELECT * INTO challenge_row FROM public.challenges
            WHERE id = NEW.challenge_id;
            IF NOT FOUND OR challenge_row.lifecycle_policy_version <> 'participation-v1'
               OR NEW.lifecycle_policy_version <> challenge_row.lifecycle_policy_version
               OR challenge_row.published_at IS NULL THEN
                RAISE EXCEPTION 'Finalization requires published participation-v1';
            END IF;
            cutoff_at := CASE WHEN challenge_row.closed_at IS NULL
                THEN challenge_row.closes_at
                ELSE LEAST(challenge_row.closes_at, challenge_row.closed_at) END;
            IF NEW.outcome = 'unanswered' THEN
                IF cutoff_at > clock_timestamp()
                   OR NEW.finalized_at < cutoff_at
                   OR NEW.finalized_at > clock_timestamp()
                   OR EXISTS (
                    SELECT 1 FROM public.challenge_response_history h
                    WHERE h.challenge_id = NEW.challenge_id
                      AND h.student_id = NEW.student_id
                      AND h.action = 'answered'
                      AND h.received_at >= challenge_row.published_at
                      AND h.received_at < cutoff_at
                ) THEN
                    RAISE EXCEPTION 'Unanswered finalization is premature';
                END IF;
                RETURN NEW;
            END IF;
            SELECT min(h.received_at) INTO expected_anchor
            FROM public.challenge_response_history h
            WHERE h.challenge_id = NEW.challenge_id
              AND h.student_id = NEW.student_id
              AND h.action = 'answered'
              AND h.received_at >= challenge_row.published_at
              AND h.received_at < cutoff_at;
            IF expected_anchor IS NULL
               OR NEW.first_valid_received_at <> expected_anchor THEN
                RAISE EXCEPTION 'Finalization first answer anchor is inconsistent';
            END IF;
            expected_deadline := LEAST(
                expected_anchor + make_interval(
                    mins => challenge_row.answer_revision_minutes
                ),
                cutoff_at
            );
            IF NEW.revision_deadline_at <> expected_deadline
               OR NEW.revision_deadline_at > clock_timestamp()
               OR NEW.finalized_at < expected_deadline
               OR NEW.finalized_at > clock_timestamp() THEN
                RAISE EXCEPTION 'Finalization revision deadline is premature';
            END IF;
            SELECT h.* INTO selected_history
            FROM public.challenge_response_history h
            WHERE h.challenge_id = NEW.challenge_id
              AND h.student_id = NEW.student_id
              AND h.received_at >= challenge_row.published_at
              AND h.received_at < expected_deadline
              AND h.received_at < cutoff_at
            ORDER BY h.sequence_epoch DESC, h.provider_sequence DESC
            LIMIT 1;
            IF selected_history.id IS NULL THEN
                RAISE EXCEPTION 'Finalization has no eligible terminal history';
            END IF;
            SELECT count(*) INTO tied_count
            FROM public.challenge_response_history h
            WHERE h.challenge_id = NEW.challenge_id
              AND h.student_id = NEW.student_id
              AND h.received_at >= challenge_row.published_at
              AND h.received_at < expected_deadline
              AND h.received_at < cutoff_at
              AND (h.sequence_epoch, h.provider_sequence) =
                  (selected_history.sequence_epoch, selected_history.provider_sequence);
            IF tied_count <> 1 OR NEW.final_response_history_id <> selected_history.id
               OR (NEW.outcome = 'answered' AND selected_history.action <> 'answered')
               OR (NEW.outcome = 'withdrawn'
                   AND selected_history.action <> 'retracted') THEN
                RAISE EXCEPTION 'Finalization terminal evidence is ambiguous';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_challenge_response_finalizations_validate
        BEFORE INSERT ON public.challenge_response_finalizations
        FOR EACH ROW EXECUTE FUNCTION
            public.dc_challenge_response_finalizations_validate();

        CREATE FUNCTION public.dc_challenge_response_finalizations_reject_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'challenge_response_finalizations is append-only'
                USING ERRCODE = '55000';
        END;
        $$;
        CREATE TRIGGER trg_challenge_response_finalizations_append_only
        BEFORE UPDATE OR DELETE ON public.challenge_response_finalizations
        FOR EACH ROW EXECUTE FUNCTION
            public.dc_challenge_response_finalizations_reject_mutation()
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM public.challenge_response_finalizations) THEN
                RAISE EXCEPTION
                    'Cannot downgrade while immutable finalizations exist';
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.challenge_response_history
                GROUP BY challenge_id, student_id, sequence_epoch, provider_sequence
                HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION
                    'Cannot restore unique response sequence while duplicates exist';
            END IF;
        END;
        $$
        """
    )
    op.execute(
        "DROP TRIGGER trg_challenge_response_finalizations_append_only "
        "ON public.challenge_response_finalizations; "
        "DROP TRIGGER trg_challenge_response_finalizations_validate "
        "ON public.challenge_response_finalizations; "
        "DROP FUNCTION public.dc_challenge_response_finalizations_reject_mutation(); "
        "DROP FUNCTION public.dc_challenge_response_finalizations_validate()"
    )
    op.drop_index(
        "ix_challenge_response_finalizations_student_challenge",
        table_name="challenge_response_finalizations",
        schema="public",
    )
    op.drop_table("challenge_response_finalizations", schema="public")
    op.drop_index(
        "uq_challenge_response_history_applied_sequence",
        table_name="challenge_response_history",
        schema="public",
    )
    op.drop_constraint(
        "uq_challenge_response_history_id_participant",
        "challenge_response_history",
        schema="public",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_challenge_response_history_sequence",
        "challenge_response_history",
        ["challenge_id", "student_id", "sequence_epoch", "provider_sequence"],
        schema="public",
    )
    op.drop_constraint(
        "ck_challenge_response_history_acceptance_disposition",
        "challenge_response_history",
        schema="public",
        type_="check",
    )
    op.drop_column(
        "challenge_response_history", "acceptance_disposition", schema="public"
    )
