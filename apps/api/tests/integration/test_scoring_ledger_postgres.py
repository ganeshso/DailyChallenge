"""Guarded PostgreSQL persistence checks for DC-72 scoring records."""

from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.modules.messaging.models import ChallengeResponse, ChallengeResponseHistory
from app.modules.scoring.models import ChallengeScoreSettlement, PointTransaction
from tests.integration.test_poll_answer_resolution_postgres import (
    _make_scenario,
    _process,
)

pytestmark = pytest.mark.integration


def _assert_pg_state(session: Session, record: object, expected_state: str) -> None:
    """Flush one invalid synthetic row and verify the intended PostgreSQL error."""
    with pytest.raises(DBAPIError) as captured:
        with session.begin_nested():
            session.add(record)
            session.flush()
    assert getattr(captured.value.orig, "sqlstate", None) == expected_state


def _scenario_ids(session: Session, challenge_id: UUID) -> tuple[UUID, UUID]:
    association_id = session.scalar(
        text(
            "SELECT id FROM provider_poll_associations WHERE publication_outbox_id = "
            "(SELECT id FROM message_outbox WHERE challenge_id=:challenge_id)"
        ),
        {"challenge_id": challenge_id},
    )
    participant_id = session.scalar(
        text("SELECT student_id FROM challenge_participants WHERE challenge_id=:id"),
        {"id": challenge_id},
    )
    assert association_id is not None
    assert participant_id is not None
    return association_id, participant_id


def _settlement(
    challenge,
    association_id: UUID,
    actor_id: UUID,
    *,
    answered: int = 0,
    correct: int = 0,
) -> ChallengeScoreSettlement:
    return ChallengeScoreSettlement(
        challenge_id=challenge.id,
        provider_poll_association_id=association_id,
        closes_at_snapshot=challenge.closes_at,
        closed_at_snapshot=challenge.closed_at,
        effective_cutoff=min(challenge.closes_at, challenge.closed_at),
        participant_count=1,
        answered_count=answered,
        correct_count=correct,
        settled_by_user_profile_id=actor_id,
    )


def test_scoring_ledger_constraints_security_and_immutability(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, _, _, _ = _make_scenario(
        integration_session, profile_identity, challenge_status="closed"
    )
    association_id, participant_id = _scenario_ids(integration_session, challenge.id)
    settlement = _settlement(challenge, association_id, profile_identity)
    integration_session.add(settlement)
    integration_session.flush()
    ledger = PointTransaction(
        settlement_id=settlement.id,
        challenge_id=challenge.id,
        student_id=participant_id,
        outcome="unanswered",
        points=0,
    )
    integration_session.add(ledger)
    integration_session.flush()

    _assert_pg_state(
        integration_session,
        _settlement(challenge, association_id, profile_identity),
        "23505",
    )
    _assert_pg_state(
        integration_session,
        PointTransaction(
            settlement_id=settlement.id,
            challenge_id=challenge.id,
            student_id=participant_id,
            outcome="unanswered",
            points=0,
        ),
        "23505",
    )

    for statement, row_id in (
        (
            "UPDATE challenge_score_settlements SET policy_version='other' "
            "WHERE id=:id",
            settlement.id,
        ),
        ("DELETE FROM challenge_score_settlements WHERE id=:id", settlement.id),
        ("UPDATE point_transactions SET points=1 WHERE id=:id", ledger.id),
        ("DELETE FROM point_transactions WHERE id=:id", ledger.id),
    ):
        with pytest.raises(DBAPIError) as captured:
            with integration_session.begin_nested():
                integration_session.execute(text(statement), {"id": row_id})
        assert getattr(captured.value.orig, "sqlstate", None) == "55000"

    security = integration_session.execute(
        text(
            "SELECT c.relname,c.relrowsecurity,"
            "has_table_privilege('anon',c.oid,'SELECT'),"
            "has_table_privilege('authenticated',c.oid,'INSERT') "
            "FROM pg_class c WHERE c.oid IN "
            "('public.challenge_score_settlements'::regclass,"
            "'public.point_transactions'::regclass)"
        )
    ).all()
    assert len(security) == 2
    assert all(row.relrowsecurity and not row[2] and not row[3] for row in security)

    for role, statement in (
        ("anon", "SELECT id FROM challenge_score_settlements"),
        (
            "authenticated",
            "INSERT INTO point_transactions "
            "(settlement_id,challenge_id,student_id,outcome,points) "
            "VALUES (:settlement_id,:challenge_id,:student_id,'unanswered',0)",
        ),
    ):
        with pytest.raises(DBAPIError) as captured:
            with integration_session.begin_nested():
                integration_session.execute(text(f"SET LOCAL ROLE {role}"))
                integration_session.execute(
                    text(statement),
                    {
                        "settlement_id": settlement.id,
                        "challenge_id": challenge.id,
                        "student_id": participant_id,
                    },
                )
        assert getattr(captured.value.orig, "sqlstate", None) == "42501"


def test_scoring_invalid_insertions_isolate_expected_constraints(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, _, _, _ = _make_scenario(
        integration_session, profile_identity, challenge_status="closed"
    )
    association_id, participant_id = _scenario_ids(integration_session, challenge.id)

    bad_cutoff = _settlement(challenge, association_id, profile_identity)
    bad_cutoff.effective_cutoff = challenge.closed_at + timedelta(seconds=1)
    _assert_pg_state(integration_session, bad_cutoff, "23514")

    bad_counts = _settlement(challenge, association_id, profile_identity)
    bad_counts.answered_count = 2
    bad_counts.correct_count = 1
    _assert_pg_state(integration_session, bad_counts, "23514")

    settlement = _settlement(challenge, association_id, profile_identity)
    integration_session.add(settlement)
    integration_session.flush()

    invalid_rows = (
        PointTransaction(
            settlement_id=settlement.id,
            challenge_id=challenge.id,
            student_id=UUID(int=0),
            outcome="unanswered",
            points=0,
        ),
        PointTransaction(
            settlement_id=UUID(int=0),
            challenge_id=challenge.id,
            student_id=participant_id,
            outcome="unanswered",
            points=0,
        ),
        PointTransaction(
            settlement_id=settlement.id,
            challenge_id=challenge.id,
            student_id=participant_id,
            outcome="unknown",
            points=0,
        ),
        PointTransaction(
            settlement_id=settlement.id,
            challenge_id=challenge.id,
            student_id=participant_id,
            outcome="correct",
            points=10,
        ),
        PointTransaction(
            settlement_id=settlement.id,
            challenge_id=challenge.id,
            student_id=participant_id,
            outcome="unanswered",
            points=-1,
        ),
    )
    expected_states = ("23503", "23503", "23514", "23514", "23514")
    for invalid, expected_state in zip(invalid_rows, expected_states, strict=True):
        _assert_pg_state(integration_session, invalid, expected_state)


def test_response_history_evidence_is_validated_against_participant(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge_a, _, inbox_a, _, _ = _make_scenario(
        integration_session, profile_identity, challenge_status="closed"
    )
    assert _process(integration_session, inbox_a).disposition == "accepted"
    association_a, participant_a = _scenario_ids(integration_session, challenge_a.id)
    response = (
        integration_session.query(ChallengeResponse)
        .filter_by(challenge_id=challenge_a.id, student_id=participant_a)
        .one()
    )
    history = (
        integration_session.query(ChallengeResponseHistory)
        .filter_by(challenge_id=challenge_a.id, student_id=participant_a)
        .one()
    )
    settlement_a = _settlement(
        challenge_a, association_a, profile_identity, answered=1, correct=1
    )
    integration_session.add(settlement_a)
    integration_session.flush()
    valid = PointTransaction(
        settlement_id=settlement_a.id,
        challenge_id=challenge_a.id,
        student_id=participant_a,
        final_response_id=response.id,
        final_response_history_id=history.id,
        outcome="correct",
        points=10,
    )
    integration_session.add(valid)
    integration_session.flush()

    challenge_b, _, _, _, _ = _make_scenario(
        integration_session, profile_identity, challenge_status="closed"
    )
    association_b, participant_b = _scenario_ids(integration_session, challenge_b.id)
    settlement_b = _settlement(challenge_b, association_b, profile_identity)
    integration_session.add(settlement_b)
    integration_session.flush()

    _assert_pg_state(
        integration_session,
        PointTransaction(
            settlement_id=settlement_b.id,
            challenge_id=challenge_b.id,
            student_id=UUID(int=0),
            outcome="unanswered",
            points=0,
        ),
        "23503",
    )
    _assert_pg_state(
        integration_session,
        PointTransaction(
            settlement_id=settlement_b.id,
            challenge_id=challenge_b.id,
            student_id=participant_b,
            final_response_id=response.id,
            final_response_history_id=history.id,
            outcome="correct",
            points=10,
        ),
        "23503",
    )
