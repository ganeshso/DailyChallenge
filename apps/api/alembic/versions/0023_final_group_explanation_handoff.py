"""Persist authoritative poll closure and final explanation handoff."""

import sqlalchemy as sa

from alembic import op

revision = "0023_group_explanation_handoff"
down_revision = "0022_participation_encouragement"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "provider_poll_associations",
        sa.Column("challenge_id", sa.Uuid(), nullable=True),
        schema="public",
    )
    op.execute(
        "UPDATE public.provider_poll_associations AS a "
        "SET challenge_id = o.challenge_id "
        "FROM public.message_outbox AS o WHERE o.id = a.publication_outbox_id"
    )
    op.alter_column(
        "provider_poll_associations",
        "challenge_id",
        nullable=False,
        schema="public",
    )
    op.create_foreign_key(
        "fk_provider_poll_associations_challenge",
        "provider_poll_associations",
        "challenges",
        ["challenge_id"],
        ["id"],
        source_schema="public",
        referent_schema="public",
        ondelete="RESTRICT",
        onupdate="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_provider_poll_associations_challenge_id",
        "provider_poll_associations",
        ["challenge_id", "id"],
        schema="public",
    )

    op.add_column(
        "message_outbox",
        sa.Column("provider_poll_association_id", sa.Uuid(), nullable=True),
        schema="public",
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
    op.create_check_constraint(
        "ck_message_outbox_final_group_payload",
        "message_outbox",
        "event_type <> 'final_group_explanation' OR ("
        "payload - ARRAY['challenge_id', 'learning_group_id', 'question_id', "
        "'provider_poll_association_id', 'text', 'idempotency_key'] "
        "= '{}'::jsonb AND "
        "payload ?& ARRAY['challenge_id', 'learning_group_id', 'question_id', "
        "'text', 'provider_poll_association_id', 'idempotency_key'] AND "
        "payload->>'text' IS NOT NULL AND "
        "length(btrim(payload->>'text', ' ' || chr(9) || chr(10) || chr(11) "
        "|| chr(12) || chr(13))) BETWEEN 1 AND 4096)",
        schema="public",
    )
    op.create_foreign_key(
        "fk_message_outbox_original_poll_association",
        "message_outbox",
        "provider_poll_associations",
        ["challenge_id", "provider_poll_association_id"],
        ["challenge_id", "id"],
        source_schema="public",
        referent_schema="public",
        ondelete="RESTRICT",
        onupdate="RESTRICT",
    )

    op.drop_constraint(
        "ck_messaging_inbound_updates_event_kind",
        "messaging_inbound_updates",
        schema="public",
        type_="check",
    )
    op.create_check_constraint(
        "ck_messaging_inbound_updates_event_kind",
        "messaging_inbound_updates",
        "event_kind IN ('poll_answer', 'private_identity_start', 'poll_state')",
        schema="public",
    )
    op.create_table(
        "provider_poll_closure_evidence",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("challenge_id", sa.Uuid(), nullable=False),
        sa.Column("provider_poll_association_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_source", sa.Text(), nullable=False),
        sa.Column("close_outbox_id", sa.Uuid(), nullable=True),
        sa.Column("inbound_update_id", sa.Uuid(), nullable=True),
        sa.Column(
            "observed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "evidence_source IN ('stop_poll_result', 'telegram_poll_update')",
            name="ck_provider_poll_closure_evidence_source",
        ),
        sa.CheckConstraint(
            "(evidence_source = 'stop_poll_result' AND close_outbox_id IS NOT NULL "
            "AND inbound_update_id IS NULL) OR "
            "(evidence_source = 'telegram_poll_update' AND "
            "inbound_update_id IS NOT NULL AND close_outbox_id IS NULL)",
            name="ck_provider_poll_closure_evidence_reference_shape",
        ),
        sa.ForeignKeyConstraint(
            ["challenge_id", "provider_poll_association_id"],
            [
                "public.provider_poll_associations.challenge_id",
                "public.provider_poll_associations.id",
            ],
            name="fk_provider_poll_closure_evidence_poll_association",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["close_outbox_id"],
            ["public.message_outbox.id"],
            name="fk_provider_poll_closure_evidence_close_outbox",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["inbound_update_id"],
            ["public.messaging_inbound_updates.id"],
            name="fk_provider_poll_closure_evidence_inbound_update",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_provider_poll_closure_evidence"),
        sa.UniqueConstraint(
            "close_outbox_id",
            name="uq_provider_poll_closure_evidence_close_outbox",
        ),
        sa.UniqueConstraint(
            "inbound_update_id",
            name="uq_provider_poll_closure_evidence_inbound",
        ),
        schema="public",
    )
    op.create_index(
        "ix_provider_poll_closure_evidence_challenge_poll",
        "provider_poll_closure_evidence",
        ["challenge_id", "provider_poll_association_id"],
        schema="public",
    )
    op.execute(
        "ALTER TABLE public.provider_poll_closure_evidence ENABLE ROW LEVEL SECURITY; "
        "REVOKE ALL ON TABLE public.provider_poll_closure_evidence "
        "FROM PUBLIC, anon, authenticated"
    )
    op.execute(
        """
        CREATE FUNCTION public.dc_provider_poll_closure_evidence_validate()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            association_row public.provider_poll_associations%ROWTYPE;
            source_row public.message_outbox%ROWTYPE;
            inbound_row public.messaging_inbound_updates%ROWTYPE;
        BEGIN
            SELECT * INTO association_row
            FROM public.provider_poll_associations
            WHERE id = NEW.provider_poll_association_id
              AND challenge_id = NEW.challenge_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Closure evidence poll association mismatch';
            END IF;
            IF NEW.evidence_source = 'stop_poll_result' THEN
                SELECT closing.* INTO source_row
                FROM public.message_outbox AS closing
                JOIN public.message_outbox AS publication
                  ON publication.id = association_row.publication_outbox_id
                WHERE closing.id = NEW.close_outbox_id
                  AND closing.challenge_id = NEW.challenge_id
                  AND closing.event_type = 'challenge_closed'
                  AND closing.delivery_status = 'processing'
                  AND closing.provider_reference = publication.provider_reference;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Closure evidence requires original close event';
                END IF;
            ELSE
                SELECT * INTO inbound_row FROM public.messaging_inbound_updates
                WHERE id = NEW.inbound_update_id
                  AND provider = association_row.provider
                  AND provider_account_id = association_row.provider_account_id
                  AND event_kind = 'poll_state'
                  AND provider_poll_association_id = NEW.provider_poll_association_id
                  AND normalized_payload->>'poll_id' = association_row.provider_poll_id
                  AND normalized_payload->>'is_closed' = 'true';
                IF NOT FOUND THEN
                    RAISE EXCEPTION
                    'Closure evidence requires exact closed poll update';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_provider_poll_closure_evidence_validate
        BEFORE INSERT ON public.provider_poll_closure_evidence
        FOR EACH ROW
        EXECUTE FUNCTION public.dc_provider_poll_closure_evidence_validate();

        CREATE FUNCTION public.dc_provider_poll_closure_evidence_reject_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'provider_poll_closure_evidence is append-only'
                USING ERRCODE = '55000';
        END;
        $$;
        CREATE TRIGGER trg_provider_poll_closure_evidence_append_only
        BEFORE UPDATE OR DELETE ON public.provider_poll_closure_evidence
        FOR EACH ROW
        EXECUTE FUNCTION public.dc_provider_poll_closure_evidence_reject_mutation();

        CREATE FUNCTION public.dc_message_outbox_final_group_explanation_validate()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            explanation_text text;
            publication_id uuid;
            group_id uuid;
        BEGIN
            IF NEW.event_type <> 'final_group_explanation' THEN
                RETURN NEW;
            END IF;
            SELECT a.publication_outbox_id, q.explanation, c.learning_group_id
            INTO publication_id, explanation_text, group_id
            FROM public.provider_poll_associations AS a
            JOIN public.message_outbox AS publication
              ON publication.id = a.publication_outbox_id
            JOIN public.challenges AS c ON c.id = NEW.challenge_id
            JOIN public.questions AS q ON q.id = c.question_id
            WHERE a.id = NEW.provider_poll_association_id
              AND a.challenge_id = NEW.challenge_id
              AND publication.challenge_id = NEW.challenge_id
              AND publication.event_type = 'challenge_published'
              AND publication.delivery_status = 'sent'
              AND publication.provider_reference IS NOT NULL
              AND c.status = 'closed'
              AND c.lifecycle_policy_version = 'participation-v1'
              AND q.status IN ('published', 'archived')
              AND length(btrim(q.explanation, ' ' || chr(9) || chr(10) || chr(11)
                    || chr(12) || chr(13))) BETWEEN 1 AND 4096
              AND translate(q.explanation, E'\n\r\t', '') !~ '[[:cntrl:]]';
            IF publication_id IS NULL THEN
                RAISE EXCEPTION
                    'Final group explanation lacks closed challenge evidence';
            END IF;
            IF NEW.payload->>'challenge_id' IS DISTINCT FROM NEW.challenge_id::text
               OR NEW.payload->>'learning_group_id' IS DISTINCT FROM group_id::text
               OR NEW.payload->>'question_id' IS DISTINCT FROM (
                    SELECT question_id::text FROM public.challenges
                    WHERE id = NEW.challenge_id
               )
               OR NEW.payload->>'provider_poll_association_id' IS DISTINCT FROM
                    NEW.provider_poll_association_id::text
               OR NEW.payload->>'idempotency_key' IS DISTINCT FROM NEW.idempotency_key
               OR NEW.idempotency_key IS DISTINCT FROM
                    ('final-group-explanation:' || NEW.challenge_id::text)
               OR NEW.payload->>'text' IS DISTINCT FROM btrim(
                    explanation_text,
                    ' ' || chr(9) || chr(10) || chr(11) || chr(12) || chr(13)
               ) THEN
                RAISE EXCEPTION
                    'Final group explanation payload is not frozen evidence';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM public.provider_poll_closure_evidence e
                WHERE e.challenge_id = NEW.challenge_id
                  AND e.provider_poll_association_id = NEW.provider_poll_association_id
            ) THEN
                RAISE EXCEPTION
                    'Final group explanation lacks provider closure evidence';
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.challenge_participants p
                LEFT JOIN public.challenge_response_finalizations f
                  ON f.challenge_id = p.challenge_id
                 AND f.student_id = p.student_id
                 AND f.lifecycle_policy_version = 'participation-v1'
                WHERE p.challenge_id = NEW.challenge_id AND f.id IS NULL
            ) THEN
                RAISE EXCEPTION 'Final group explanation lacks complete finalization';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_message_outbox_final_group_explanation_validate
        BEFORE INSERT ON public.message_outbox
        FOR EACH ROW
        EXECUTE FUNCTION public.dc_message_outbox_final_group_explanation_validate();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM public.provider_poll_closure_evidence)
               OR EXISTS (
                    SELECT 1 FROM public.message_outbox
                    WHERE event_type = 'final_group_explanation'
               ) THEN
                RAISE EXCEPTION 'Cannot downgrade while DC-80 closure or '
                    'explanation evidence exists';
            END IF;
        END;
        $$
        """
    )
    op.execute(
        "DROP TRIGGER trg_message_outbox_final_group_explanation_validate "
        "ON public.message_outbox; "
        "DROP FUNCTION public.dc_message_outbox_final_group_explanation_validate(); "
        "DROP TRIGGER trg_provider_poll_closure_evidence_append_only "
        "ON public.provider_poll_closure_evidence; "
        "DROP FUNCTION public.dc_provider_poll_closure_evidence_reject_mutation(); "
        "DROP TRIGGER trg_provider_poll_closure_evidence_validate "
        "ON public.provider_poll_closure_evidence; "
        "DROP FUNCTION public.dc_provider_poll_closure_evidence_validate()"
    )
    op.drop_index(
        "ix_provider_poll_closure_evidence_challenge_poll",
        table_name="provider_poll_closure_evidence",
        schema="public",
    )
    op.drop_table("provider_poll_closure_evidence", schema="public")
    op.drop_constraint(
        "ck_messaging_inbound_updates_event_kind",
        "messaging_inbound_updates",
        schema="public",
        type_="check",
    )
    op.create_check_constraint(
        "ck_messaging_inbound_updates_event_kind",
        "messaging_inbound_updates",
        "event_kind IN ('poll_answer', 'private_identity_start')",
        schema="public",
    )
    op.drop_constraint(
        "fk_message_outbox_original_poll_association",
        "message_outbox",
        schema="public",
        type_="foreignkey",
    )
    op.drop_constraint(
        "ck_message_outbox_final_group_payload",
        "message_outbox",
        schema="public",
        type_="check",
    )
    op.drop_constraint(
        "ck_message_outbox_final_group_association",
        "message_outbox",
        schema="public",
        type_="check",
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
        "'challenge_closed', 'participation_threshold_reached')",
        schema="public",
    )
    op.drop_column("message_outbox", "provider_poll_association_id", schema="public")
    op.drop_constraint(
        "uq_provider_poll_associations_challenge_id",
        "provider_poll_associations",
        schema="public",
        type_="unique",
    )
    op.drop_constraint(
        "fk_provider_poll_associations_challenge",
        "provider_poll_associations",
        schema="public",
        type_="foreignkey",
    )
    op.drop_column("provider_poll_associations", "challenge_id", schema="public")
