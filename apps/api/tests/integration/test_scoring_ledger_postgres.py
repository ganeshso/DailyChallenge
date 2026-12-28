"""Guarded PostgreSQL persistence checks for DC-72 scoring records."""

from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.modules.scoring.models import ChallengeScoreSettlement, PointTransaction
from tests.integration.test_poll_answer_resolution_postgres import _make_scenario

pytestmark = pytest.mark.integration


def test_scoring_ledger_constraints_security_and_immutability(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, _, _, _ = _make_scenario(
        integration_session, profile_identity, challenge_status="closed"
    )
    association_id = integration_session.scalar(
        text(
            "SELECT id FROM provider_poll_associations WHERE publication_outbox_id = "
            "(SELECT id FROM message_outbox WHERE challenge_id=:challenge_id)"
        ),
        {"challenge_id": challenge.id},
    )
    assert association_id is not None
    participant_id = integration_session.scalar(
        text("SELECT student_id FROM challenge_participants WHERE challenge_id=:id"),
        {"id": challenge.id},
    )
    assert participant_id is not None
    settlement = ChallengeScoreSettlement(
        challenge_id=challenge.id,
        provider_poll_association_id=association_id,
        closes_at_snapshot=challenge.closes_at,
        closed_at_snapshot=challenge.closed_at,
        effective_cutoff=min(challenge.closes_at, challenge.closed_at),
        participant_count=1,
        answered_count=0,
        correct_count=0,
        settled_by_user_profile_id=profile_identity,
    )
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

    for duplicate in (
        ChallengeScoreSettlement(
            challenge_id=challenge.id,
            provider_poll_association_id=association_id,
            closes_at_snapshot=challenge.closes_at,
            closed_at_snapshot=challenge.closed_at,
            effective_cutoff=min(challenge.closes_at, challenge.closed_at),
            participant_count=1,
            answered_count=0,
            correct_count=0,
            settled_by_user_profile_id=profile_identity,
        ),
        PointTransaction(
            settlement_id=settlement.id,
            challenge_id=challenge.id,
            student_id=participant_id,
            outcome="unanswered",
            points=0,
        ),
    ):
        with pytest.raises(DBAPIError):
            with integration_session.begin_nested():
                integration_session.add(duplicate)
                integration_session.flush()

    for statement in (
        "UPDATE challenge_score_settlements SET policy_version='other' WHERE id=:id",
        "DELETE FROM challenge_score_settlements WHERE id=:id",
        "UPDATE point_transactions SET points=1 WHERE id=:id",
        "DELETE FROM point_transactions WHERE id=:id",
    ):
        row_id = (
            settlement.id if "challenge_score_settlements" in statement else ledger.id
        )
        with pytest.raises(DBAPIError):
            with integration_session.begin_nested():
                integration_session.execute(text(statement), {"id": row_id})

    denied = integration_session.execute(
        text(
            "SELECT c.relname,c.relrowsecurity,"
            "has_table_privilege('anon',c.oid,'SELECT'),"
            "has_table_privilege('authenticated',c.oid,'INSERT') "
            "FROM pg_class c WHERE c.oid IN "
            "('public.challenge_score_settlements'::regclass,"
            "'public.point_transactions'::regclass)"
        )
    ).all()
    assert len(denied) == 2
    assert all(row.relrowsecurity and not row[2] and not row[3] for row in denied)
    for role, statement in (
        ("anon", "SELECT id FROM challenge_score_settlements"),
        (
            "authenticated",
            "INSERT INTO point_transactions "
            "(settlement_id,challenge_id,student_id,outcome,points) "
            "VALUES (:settlement_id,:challenge_id,:student_id,'unanswered',0)",
        ),
    ):
        with pytest.raises(DBAPIError):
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


def test_scoring_count_and_evidence_checks_reject_invalid_rows(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, _, _, _ = _make_scenario(
        integration_session, profile_identity, challenge_status="closed"
    )
    association_id = integration_session.scalar(
        text(
            "SELECT id FROM provider_poll_associations WHERE publication_outbox_id = "
            "(SELECT id FROM message_outbox WHERE challenge_id=:challenge_id)"
        ),
        {"challenge_id": challenge.id},
    )
    assert association_id is not None
    with pytest.raises(DBAPIError):
        with integration_session.begin_nested():
            integration_session.add(
                ChallengeScoreSettlement(
                    challenge_id=challenge.id,
                    provider_poll_association_id=association_id,
                    closes_at_snapshot=challenge.closes_at,
                    closed_at_snapshot=challenge.closed_at,
                    effective_cutoff=challenge.closed_at + timedelta(seconds=1),
                    participant_count=1,
                    answered_count=2,
                    correct_count=1,
                    settled_by_user_profile_id=profile_identity,
                )
            )
            integration_session.flush()

    participant_id = integration_session.scalar(
        text("SELECT student_id FROM challenge_participants WHERE challenge_id=:id"),
        {"id": challenge.id},
    )
    settlement = ChallengeScoreSettlement(
        challenge_id=challenge.id,
        provider_poll_association_id=association_id,
        closes_at_snapshot=challenge.closes_at,
        closed_at_snapshot=challenge.closed_at,
        effective_cutoff=min(challenge.closes_at, challenge.closed_at),
        participant_count=1,
        answered_count=0,
        correct_count=0,
        settled_by_user_profile_id=profile_identity,
    )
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
    )
    for invalid in invalid_rows:
        with pytest.raises(DBAPIError):
            with integration_session.begin_nested():
                integration_session.add(invalid)
                integration_session.flush()
    with pytest.raises(DBAPIError):
        with integration_session.begin_nested():
            integration_session.add(
                PointTransaction(
                    settlement_id=settlement.id,
                    challenge_id=challenge.id,
                    student_id=participant_id,
                    outcome="correct",
                    points=-1,
                )
            )
            integration_session.flush()
