"""Guarded PostgreSQL coverage for DC-73 challenge settlement."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.messaging.inbound_repository import InboundClaim
from app.modules.messaging.models import (
    ChallengeResponse,
    ChallengeResponseHistory,
    MessageOutbox,
    MessagingInboundUpdate,
    ProviderPollAssociation,
)
from app.modules.messaging.providers.telegram import _encode_reference, _PollReference
from app.modules.messaging.response_service import (
    process_poll_answer_claim,
    process_poll_answer_in_session,
)
from app.modules.scoring import routes as scoring_routes
from app.modules.scoring.models import ChallengeScoreSettlement, PointTransaction
from app.modules.scoring.services import settle_challenge
from app.modules.users.models import ApplicationRole, UserProfile, UserProfileRole
from app.modules.users.services import ActiveUserProfile, get_user_session
from tests.integration.test_poll_answer_resolution_postgres import (
    _add_poll_answer,
    _make_scenario,
)

pytestmark = pytest.mark.integration


def _scoring_scenario(session: Session, profile_id: UUID, **kwargs):
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    return _make_scenario(
        session, profile_id, account_id=str(bot_id), bot_id=bot_id, **kwargs
    )


def _process_scoring(session: Session, inbox: MessagingInboundUpdate):
    assert inbox.claim_token is not None
    return process_poll_answer_in_session(
        session,
        Settings(
            _env_file=None, telegram_webhook_bot_id=int(inbox.provider_account_id)
        ),
        InboundClaim(inbox.id, inbox.claim_token),
    )


def _teacher(profile_id: UUID) -> ActiveUserProfile:
    return ActiveUserProfile(
        profile=UserProfile(
            id=profile_id,
            display_name="DC-73 synthetic teacher",
            account_status="active",
        ),
        roles=frozenset({ApplicationRole.TEACHER}),
    )


def _grant_automation_settlement(
    session: Session,
    challenge: Challenge,
    grantor_id: UUID,
    *,
    state: str = "active",
) -> None:
    session.add(UserProfileRole(profile_id=grantor_id, role=ApplicationRole.TEACHER))
    session.flush()
    now = session.scalar(select(func.clock_timestamp()))
    values = {
        "challenge_id": challenge.id,
        "scheduled_for": now - timedelta(hours=1),
        "local_publication_time": "17:00",
        "time_zone": "Asia/Kolkata",
        "status": "published",
        "version": 2 if state == "stale" else 1,
        "approved_version": 2 if state == "stale" else 1,
        "approved_resource_snapshot": "{}",
        "approved_by_user_profile_id": grantor_id,
        "approved_at": now - timedelta(hours=1),
        "automation_authorized_by_user_profile_id": grantor_id,
        "automation_authorized_at": now - timedelta(hours=1),
        "automation_authorized_version": 1,
        "automation_revoked_at": now if state == "revoked" else None,
    }
    session.execute(
        text(
            "INSERT INTO challenge_publication_schedules("
            "challenge_id,scheduled_for,local_publication_time,time_zone,status,"
            "version,approved_version,approved_resource_snapshot,"
            "approved_by_user_profile_id,approved_at,"
            "automation_authorized_by_user_profile_id,automation_authorized_at,"
            "automation_authorized_version,automation_revoked_at) VALUES ("
            ":challenge_id,:scheduled_for,time '17:00',:time_zone,:status,:version,"
            ":approved_version,CAST(:approved_resource_snapshot AS jsonb),"
            ":approved_by_user_profile_id,:approved_at,"
            ":automation_authorized_by_user_profile_id,:automation_authorized_at,"
            ":automation_authorized_version,:automation_revoked_at)"
        ),
        values,
    )
    if state == "suspended":
        session.execute(
            text("UPDATE user_profiles SET account_status='suspended' WHERE id=:id"),
            {"id": grantor_id},
        )
    elif state == "role_removed":
        session.execute(
            text("DELETE FROM user_profile_roles WHERE profile_id=:id"),
            {"id": grantor_id},
        )


@pytest.mark.parametrize(
    "grant_state",
    ["missing", "revoked", "stale", "suspended", "role_removed"],
)
def test_automation_settlement_rejects_inactive_human_grants(
    integration_session: Session,
    profile_identity: UUID,
    grant_state: str,
) -> None:
    challenge, _identity, inbox, *_ = _scoring_scenario(
        integration_session, profile_identity, challenge_status="closed"
    )
    processed = _process_scoring(integration_session, inbox)
    assert processed.disposition == "accepted"
    if grant_state != "missing":
        _grant_automation_settlement(
            integration_session, challenge, profile_identity, state=grant_state
        )
    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    with sessions() as session, pytest.raises(HTTPException):
        settle_challenge(
            session,
            None,
            challenge.id,
            automation_profile_id=profile_identity,
        )
    assert (
        integration_session.scalar(
            select(ChallengeScoreSettlement.id).where(
                ChallengeScoreSettlement.challenge_id == challenge.id
            )
        )
        is None
    )


def test_automation_settlement_waits_for_definitive_evidence_then_scores_once(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    challenge, _identity, inbox, *_ = _scoring_scenario(
        integration_session, profile_identity
    )
    now = integration_session.scalar(select(func.clock_timestamp()))
    challenge.status = "closed"
    challenge.closed_at = now + timedelta(minutes=5)
    _grant_automation_settlement(integration_session, challenge, profile_identity)
    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    with sessions() as session, pytest.raises(HTTPException) as blocked:
        settle_challenge(
            session,
            None,
            challenge.id,
            automation_profile_id=profile_identity,
        )
    assert blocked.value.detail == "settlement_not_ready"

    processed = process_poll_answer_claim(
        sessions,
        Settings(
            _env_file=None,
            telegram_webhook_bot_id=int(inbox.provider_account_id),
        ),
        InboundClaim(inbox.id, inbox.claim_token),
    )
    assert processed.disposition == "accepted"
    with sessions() as session:
        first = settle_challenge(
            session,
            None,
            challenge.id,
            automation_profile_id=profile_identity,
        )
    with sessions() as session:
        retry = settle_challenge(
            session,
            None,
            challenge.id,
            automation_profile_id=profile_identity,
        )
    assert first.created is True
    assert retry.created is False
    assert first.settlement.id == retry.settlement.id
    assert first.settlement.settled_by_user_profile_id == profile_identity
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(PointTransaction)
            .where(PointTransaction.settlement_id == first.settlement.id)
        )
        == 1
    )


def _client_for(integration_session: Session, current: ActiveUserProfile) -> TestClient:
    app = FastAPI()
    app.include_router(scoring_routes.router, prefix="/api/v1")
    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    def session_override():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_user_session] = session_override
    app.dependency_overrides[scoring_routes._staff] = lambda: current
    return TestClient(app)


def test_participation_policy_refuses_legacy_current_response_scoring(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _identity, _inbox, _correct_option, _incorrect_option = (
        _scoring_scenario(
            integration_session,
            profile_identity,
            challenge_status="closed",
            lifecycle_policy_version="participation-v1",
        )
    )
    with pytest.raises(HTTPException) as blocked:
        settle_challenge(integration_session, _teacher(profile_identity), challenge.id)
    assert blocked.value.status_code == 409
    assert blocked.value.detail == "settlement_not_ready"
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeScoreSettlement)
            .where(ChallengeScoreSettlement.challenge_id == challenge.id)
        )
        == 0
    )


def test_dc73_settlement_waits_for_inbound_and_is_idempotent(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, identity, inbox, _correct_option, _incorrect_option = _scoring_scenario(
        integration_session,
        profile_identity,
        extra_participants=1,
        challenge_status="closed",
    )
    assert identity is not None
    participant_id = identity.student_id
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
            provider_account_id=inbox.provider_account_id,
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

    client = _client_for(integration_session, _teacher(profile_identity))

    # A processing receipt inside the challenge window is a sanitized HTTP blocker.
    not_ready = client.post(f"/api/v1/challenges/{challenge.id}/settle")
    assert not_ready.status_code == 409
    assert not_ready.json() == {"detail": "settlement_not_ready"}
    assert (
        integration_session.get(MessagingInboundUpdate, inbox.id).status == "processing"
    )

    claim = InboundClaim(inbox.id, inbox.claim_token)
    settings = Settings(
        _env_file=None, telegram_webhook_bot_id=int(inbox.provider_account_id)
    )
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

    first = client.post(f"/api/v1/challenges/{challenge.id}/settle")
    assert first.status_code == 201
    body = first.json()
    settlement_id = UUID(body["settlement_id"])
    assert body["challenge_id"] == str(challenge.id)
    assert body["policy_version"] == "scoring-v1"
    settlement = integration_session.get(ChallengeScoreSettlement, settlement_id)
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

    retry = client.post(f"/api/v1/challenges/{challenge.id}/settle")
    assert retry.status_code == 200
    assert retry.json()["settlement_id"] == str(settlement.id)


def test_dc73_http_authorization_precedes_lifecycle_error(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, *_ = _scoring_scenario(integration_session, profile_identity)
    client = _client_for(integration_session, _teacher(uuid4()))
    denied = client.post(f"/api/v1/challenges/{challenge.id}/settle")
    assert denied.status_code == 403
    assert denied.json() == {"detail": "Forbidden."}

    owner_client = _client_for(integration_session, _teacher(profile_identity))
    lifecycle = owner_client.post(f"/api/v1/challenges/{challenge.id}/settle")
    assert lifecycle.status_code == 409
    assert lifecycle.json() == {"detail": "challenge_not_settleable"}


@pytest.mark.parametrize(
    "reference_kind", ("malformed", "challenge", "provider", "poll", "chat", "message")
)
def test_dc73_invalid_publication_reference_fails_closed(
    integration_session: Session,
    profile_identity: UUID,
    reference_kind: str,
) -> None:
    challenge, *_ = _scoring_scenario(
        integration_session, profile_identity, challenge_status="closed"
    )
    association, publication = integration_session.execute(
        select(ProviderPollAssociation, MessageOutbox)
        .join(
            MessageOutbox,
            MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
        )
        .where(MessageOutbox.challenge_id == challenge.id)
    ).one()
    if reference_kind == "malformed":
        publication.provider_reference = "malformed-reference"
    else:
        bot_id = int(association.provider_account_id)
        chat_id = int(association.provider_chat_id)
        reference_challenge_id = challenge.id
        message_id = int(association.provider_message_id)
        poll_id = association.provider_poll_id
        if reference_kind == "challenge":
            reference_challenge_id = uuid4()
        elif reference_kind == "provider":
            bot_id += 1
        elif reference_kind == "poll":
            poll_id = f"mismatch-{uuid4()}"
        elif reference_kind == "chat":
            chat_id -= 1
        elif reference_kind == "message":
            message_id += 1
        reference = _PollReference(
            bot_id=bot_id,
            chat_id=chat_id,
            challenge_id=reference_challenge_id,
            message_id=message_id,
            poll_id=poll_id,
        )
        publication.provider_reference = _encode_reference(reference)
    integration_session.flush()

    service_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    with service_sessions() as session:
        with pytest.raises(HTTPException) as result:
            settle_challenge(session, _teacher(profile_identity), challenge.id)
    assert result.value.status_code == 409
    assert result.value.detail == "settlement_not_ready"
    assert (
        integration_session.scalar(
            select(ChallengeScoreSettlement.id).where(
                ChallengeScoreSettlement.challenge_id == challenge.id
            )
        )
        is None
    )
    assert (
        integration_session.scalar(
            select(PointTransaction.id).where(
                PointTransaction.challenge_id == challenge.id
            )
        )
        is None
    )


@pytest.mark.parametrize(
    "marker_code,same_account,matching_poll,in_window,should_block",
    (
        ("sequence_boundary_ambiguous", True, True, False, True),
        ("sequence_boundary_unresolved", True, True, False, True),
        ("sequence_boundary_ambiguous", False, True, True, False),
        ("poll_payload_invalid", True, False, True, False),
        ("poll_payload_invalid", True, True, False, False),
    ),
)
def test_dc73_sequence_markers_are_sticky_and_ordinary_evidence_is_scoped(
    integration_session: Session,
    profile_identity: UUID,
    marker_code: str,
    same_account: bool,
    matching_poll: bool,
    in_window: bool,
    should_block: bool,
) -> None:
    challenge, identity, inbox, *_ = _scoring_scenario(
        integration_session,
        profile_identity,
    )
    assert identity is not None
    association = integration_session.scalar(
        select(ProviderPollAssociation)
        .join(
            MessageOutbox,
            MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
        )
        .where(MessageOutbox.challenge_id == challenge.id)
    )
    assert association is not None
    terminal_at = integration_session.scalar(select(text("clock_timestamp()")))
    inbox.status = "rejected"
    inbox.processed_at = terminal_at
    inbox.claimed_at = None
    inbox.lease_expires_at = None
    inbox.claim_token = None
    inbox.last_error_code = "poll_identity_definitive_rejection"
    closure_time = terminal_at + timedelta(hours=1)
    challenge.status = "closed"
    challenge.closed_at = closure_time
    integration_session.flush()
    marker_time = (
        challenge.published_at + timedelta(seconds=1)
        if in_window
        else challenge.published_at - timedelta(seconds=1)
    )
    integration_session.add(
        MessagingInboundUpdate(
            provider=association.provider,
            provider_account_id=(
                association.provider_account_id
                if same_account
                else str(int(association.provider_account_id) + 100)
            ),
            provider_update_id=f"dc73-ambiguous-{uuid4()}",
            provider_sequence=None,
            sequence_epoch=0,
            event_kind="poll_answer",
            normalized_payload={
                "poll_id": (
                    association.provider_poll_id
                    if matching_poll
                    else f"unrelated-{uuid4()}"
                ),
                "provider_user_id": identity.provider_user_id,
            },
            status="rejected",
            attempt_count=1,
            received_at=marker_time,
            available_at=marker_time,
            processed_at=marker_time,
            last_error_code=marker_code,
        )
    )
    integration_session.flush()
    service_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    if should_block:
        with service_sessions() as session:
            with pytest.raises(HTTPException) as result:
                settle_challenge(session, _teacher(profile_identity), challenge.id)
        assert result.value.detail == "settlement_not_ready"
        assert (
            integration_session.scalar(
                select(ChallengeScoreSettlement.id).where(
                    ChallengeScoreSettlement.challenge_id == challenge.id
                )
            )
            is None
        )
    else:
        with service_sessions() as session:
            settled = settle_challenge(
                session, _teacher(profile_identity), challenge.id
            )
        assert settled.created is True


def test_dc73_ledger_constraint_failure_rolls_back_settlement_atomically(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _identity, inbox, *_ = _scoring_scenario(
        integration_session, profile_identity
    )
    assert _process_scoring(integration_session, inbox).disposition == "accepted"
    closure_time = integration_session.scalar(
        select(text("clock_timestamp() + interval '1 hour'"))
    )
    challenge.status = "closed"
    challenge.closed_at = closure_time
    integration_session.flush()
    service_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    def invalidate_ledger_points(session: Session, *_args) -> None:
        for item in session.new:
            if isinstance(item, PointTransaction):
                item.points = -1

    event.listen(Session, "before_flush", invalidate_ledger_points)
    try:
        with service_sessions() as session:
            with pytest.raises(HTTPException) as result:
                settle_challenge(session, _teacher(profile_identity), challenge.id)
        assert result.value.status_code == 503
    finally:
        event.remove(Session, "before_flush", invalidate_ledger_points)

    assert (
        integration_session.scalar(
            select(ChallengeScoreSettlement.id).where(
                ChallengeScoreSettlement.challenge_id == challenge.id
            )
        )
        is None
    )
    assert (
        integration_session.scalar(
            select(PointTransaction.id).where(
                PointTransaction.challenge_id == challenge.id
            )
        )
        is None
    )


@pytest.mark.parametrize(
    ("final_state", "expected_outcome", "expected_points"),
    (
        ("correct", "correct", 10),
        ("incorrect", "incorrect", 0),
        ("changed_to_incorrect", "incorrect", 0),
        ("retracted", "retracted", 0),
    ),
)
def test_dc73_settlement_scores_final_response_state(
    integration_session: Session,
    profile_identity: UUID,
    final_state: str,
    expected_outcome: str,
    expected_points: int,
) -> None:
    challenge, _identity, inbox, _first_option, _second_option = _scoring_scenario(
        integration_session,
        profile_identity,
        option_ids=[1] if final_state == "incorrect" else [0],
        persistent_ids=(
            ["stable-second"] if final_state == "incorrect" else ["stable-first"]
        ),
    )
    payload_template = dict(inbox.normalized_payload)
    result = _process_scoring(integration_session, inbox)
    assert result.disposition == "accepted"
    sequence = 78
    if final_state in {"changed_to_incorrect", "retracted"}:
        changed = _add_poll_answer(
            integration_session,
            inbox,
            payload_template=payload_template,
            sequence=sequence,
            option_ids=[1],
            persistent_ids=["stable-second"],
        )
        result = _process_scoring(integration_session, changed)
        assert result.disposition == "accepted"
        sequence += 1
        if final_state == "retracted":
            withdrawal = _add_poll_answer(
                integration_session,
                inbox,
                payload_template=payload_template,
                sequence=sequence,
                option_ids=[],
                persistent_ids=[],
            )
            result = _process_scoring(integration_session, withdrawal)
            assert result.disposition == "accepted"

    now = integration_session.scalar(select(text("clock_timestamp()")))
    challenge.status = "closed"
    challenge.closed_at = now + timedelta(minutes=5)
    integration_session.flush()
    service_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    with service_sessions() as session:
        settled = settle_challenge(session, _teacher(profile_identity), challenge.id)
    ledger = integration_session.scalar(
        select(PointTransaction).where(
            PointTransaction.settlement_id == settled.settlement.id
        )
    )
    assert ledger is not None
    assert ledger.outcome == expected_outcome
    assert ledger.points == expected_points


def test_dc73_mismatched_current_history_receipt_fails_closed(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _identity, inbox, *_ = _scoring_scenario(
        integration_session, profile_identity
    )
    processed = _process_scoring(integration_session, inbox)
    assert processed.disposition == "accepted"
    closure_time = integration_session.scalar(
        select(text("clock_timestamp() + interval '1 hour'"))
    )
    challenge.status = "closed"
    challenge.closed_at = closure_time
    integration_session.flush()
    response = integration_session.scalar(
        select(ChallengeResponse).where(ChallengeResponse.challenge_id == challenge.id)
    )
    assert response is not None
    response.received_at = challenge.published_at - timedelta(microseconds=1)
    integration_session.flush()

    service_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    with service_sessions() as session:
        with pytest.raises(HTTPException) as result:
            settle_challenge(session, _teacher(profile_identity), challenge.id)
    assert result.value.status_code == 409
    assert result.value.detail == "settlement_not_ready"
    assert (
        integration_session.scalar(
            select(ChallengeScoreSettlement.id).where(
                ChallengeScoreSettlement.challenge_id == challenge.id
            )
        )
        is None
    )
    assert (
        integration_session.scalar(
            select(PointTransaction.id).where(
                PointTransaction.challenge_id == challenge.id
            )
        )
        is None
    )


def test_dc88_concurrent_manual_and_automatic_settlement_create_one_ledger(
    integration_session: Session,
    profile_identity: UUID,
    migrated_integration_engine,
) -> None:
    challenge, _identity, inbox, *_ = _scoring_scenario(
        integration_session, profile_identity
    )
    service_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    processed = process_poll_answer_claim(
        service_sessions,
        Settings(
            _env_file=None, telegram_webhook_bot_id=int(inbox.provider_account_id)
        ),
        InboundClaim(inbox.id, inbox.claim_token),
    )
    assert processed.disposition == "accepted"
    _grant_automation_settlement(integration_session, challenge, profile_identity)
    integration_session.execute(
        text("SET CONSTRAINTS trg_challenge_participants_sealed IMMEDIATE")
    )
    integration_session.commit()

    independent_sessions = sessionmaker(
        bind=migrated_integration_engine,
        class_=Session,
        expire_on_commit=False,
    )
    with independent_sessions.begin() as session:
        published_challenge = session.get(Challenge, challenge.id)
        assert published_challenge is not None
        closure_time = session.scalar(
            select(text("clock_timestamp() + interval '1 hour'"))
        )
        published_challenge.status = "closed"
        published_challenge.closed_at = closure_time
    start = Barrier(2)

    def settle_once(automated: bool):
        with independent_sessions() as session:
            start.wait(timeout=10)
            if automated:
                return settle_challenge(
                    session,
                    None,
                    challenge.id,
                    automation_profile_id=profile_identity,
                )
            return settle_challenge(session, _teacher(profile_identity), challenge.id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(settle_once, (False, True)))

    assert sum(result.created for result in results) == 1
    assert results[0].settlement.id == results[1].settlement.id
    with independent_sessions() as verify_session:
        assert (
            verify_session.scalar(
                select(func.count())
                .select_from(ChallengeScoreSettlement)
                .where(ChallengeScoreSettlement.challenge_id == challenge.id)
            )
            == 1
        )
        assert (
            verify_session.scalar(
                select(func.count())
                .select_from(PointTransaction)
                .where(PointTransaction.challenge_id == challenge.id)
            )
            == 1
        )
