"""Guarded PostgreSQL coverage for DC-73 challenge settlement."""

from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.challenges.models import ChallengeParticipant
from app.modules.messaging.inbound_repository import InboundClaim
from app.modules.messaging.models import (
    ChallengeResponse,
    ChallengeResponseHistory,
    MessagingInboundUpdate,
)
from app.modules.messaging.response_service import process_poll_answer_claim
from app.modules.scoring.models import ChallengeScoreSettlement, PointTransaction
from app.modules.scoring.services import settle_challenge
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile
from tests.integration.test_poll_answer_resolution_postgres import (
    _BOT_ID,
    _make_scenario,
)

pytestmark = pytest.mark.integration


def _teacher(profile_id: UUID) -> ActiveUserProfile:
    return ActiveUserProfile(
        profile=UserProfile(
            id=profile_id,
            display_name="DC-73 synthetic teacher",
            account_status="active",
        ),
        roles=frozenset({ApplicationRole.TEACHER}),
    )


def test_dc73_settlement_waits_for_inbound_and_is_idempotent(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _identity, inbox, _correct_option, _incorrect_option = _make_scenario(
        integration_session,
        profile_identity,
        extra_participants=1,
        challenge_status="closed",
    )
    participant_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    )
    assert participant_id is not None
    unanswered_student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id,
            ChallengeParticipant.student_id != participant_id,
        )
    )
    assert unanswered_student_id is not None
    integration_session.add(
        MessagingInboundUpdate(
            provider="telegram",
            provider_account_id=str(_BOT_ID),
            provider_update_id=f"dc73-unrelated-{uuid4()}",
            provider_sequence=88,
            sequence_epoch=0,
            event_kind="poll_answer",
            normalized_payload={
                "poll_id": f"unrelated-{uuid4()}",
                "provider_user_id": "7000000001",
                "option_ids": [0],
                "option_persistent_ids": ["stable-first"],
            },
            status="pending",
            attempt_count=0,
            received_at=inbox.received_at,
            available_at=inbox.received_at,
        )
    )
    integration_session.flush()
    service_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    # A processing receipt inside the challenge window is a readiness blocker.
    with service_sessions() as session:
        with pytest.raises(HTTPException) as not_ready:
            settle_challenge(session, _teacher(profile_identity), challenge.id)
    assert not_ready.value.status_code == 409
    assert not_ready.value.detail == "settlement_not_ready"
    assert (
        integration_session.get(MessagingInboundUpdate, inbox.id).status == "processing"
    )

    claim = InboundClaim(inbox.id, inbox.claim_token)
    settings = Settings(_env_file=None, telegram_webhook_bot_id=_BOT_ID)
    processed = process_poll_answer_claim(service_sessions, settings, claim)
    assert processed.claim_owned is True
    assert processed.disposition == "accepted"
    assert processed.is_correct is True
    integration_session.expire(inbox)
    assert inbox.provider_poll_association_id is not None
    association_id = inbox.provider_poll_association_id

    # The migration guard makes the validated internal association write-once.
    with service_sessions() as session:
        with pytest.raises(DBAPIError):
            with session.begin_nested():
                session.execute(
                    text(
                        "UPDATE messaging_inbound_updates "
                        "SET provider_poll_association_id = NULL WHERE id = :id"
                    ),
                    {"id": inbox.id},
                )

    with service_sessions() as session:
        first = settle_challenge(session, _teacher(profile_identity), challenge.id)
    assert first.created is True
    settlement = integration_session.get(ChallengeScoreSettlement, first.settlement.id)
    assert settlement is not None
    assert settlement.provider_poll_association_id == association_id
    assert settlement.participant_count == 2
    assert settlement.answered_count == 1
    assert settlement.correct_count == 1
    ledger_rows = integration_session.scalars(
        select(PointTransaction).where(PointTransaction.settlement_id == settlement.id)
    ).all()
    response = integration_session.scalar(
        select(ChallengeResponse).where(
            ChallengeResponse.challenge_id == challenge.id,
            ChallengeResponse.student_id == participant_id,
        )
    )
    history = integration_session.scalar(
        select(ChallengeResponseHistory).where(
            ChallengeResponseHistory.challenge_id == challenge.id,
            ChallengeResponseHistory.student_id == participant_id,
        )
    )
    assert len(ledger_rows) == 2
    assert response is not None
    assert history is not None
    answered = next(item for item in ledger_rows if item.student_id == participant_id)
    unanswered = next(
        item for item in ledger_rows if item.student_id == unanswered_student_id
    )
    assert answered.outcome == "correct"
    assert answered.points == 10
    assert answered.final_response_id == response.id
    assert answered.final_response_history_id == history.id
    assert unanswered.outcome == "unanswered"
    assert unanswered.points == 0
    assert unanswered.final_response_id is None
    assert unanswered.final_response_history_id is None

    with service_sessions() as session:
        retry = settle_challenge(session, _teacher(profile_identity), challenge.id)
    assert retry.created is False
    assert retry.settlement.id == settlement.id
