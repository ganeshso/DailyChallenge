"""Guarded DC-76 scoring and rewards workflow coverage."""

from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.messaging.dispatcher import (
    _claim_telegram_private_message,
    _PrivateMessageCandidate,
    _record_success,
    _run_provider,
)
from app.modules.messaging.inbound_repository import InboundClaim
from app.modules.messaging.models import (
    ChallengeResponse,
    ChallengeResponseFinalization,
    ChallengeResponseHistory,
    MessageOutbox,
)
from app.modules.messaging.providers.telegram import TelegramMessagingProvider
from app.modules.messaging.response_service import process_poll_answer_claim
from app.modules.messaging.telegram_client import TelegramBotClient
from app.modules.scoring.models import (
    ChallengeScoreSettlement,
    PointTransaction,
    StudentBadge,
)
from app.modules.scoring.services import settle_challenge
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile
from tests.integration.test_challenge_scoring_service_postgres import (
    _client_for,
    _process_scoring,
    _scoring_scenario,
    _teacher,
)
from tests.integration.test_poll_answer_resolution_postgres import (
    _add_poll_answer,
    _InboundFlowTelegramTransport,
)

pytestmark = pytest.mark.integration


def _admin(profile_id: UUID) -> ActiveUserProfile:
    return ActiveUserProfile(
        profile=UserProfile(
            id=profile_id,
            display_name="DC-76 synthetic Admin",
            account_status="active",
        ),
        roles=frozenset({ApplicationRole.ADMIN}),
    )


def _close_challenge(session: Session, challenge) -> None:
    challenge.closed_at = session.scalar(
        select(func.clock_timestamp() + text("interval '1 hour'"))
    )
    challenge.status = "closed"
    session.flush()


def _assert_challenge_unscored(session: Session, challenge_id: UUID) -> None:
    assert (
        session.scalar(
            select(ChallengeScoreSettlement.id).where(
                ChallengeScoreSettlement.challenge_id == challenge_id
            )
        )
        is None
    )
    assert (
        session.scalar(
            select(PointTransaction.id).where(
                PointTransaction.challenge_id == challenge_id
            )
        )
        is None
    )
    assert (
        session.scalar(
            select(StudentBadge.id)
            .join(
                ChallengeScoreSettlement,
                ChallengeScoreSettlement.id == StudentBadge.triggering_settlement_id,
            )
            .where(ChallengeScoreSettlement.challenge_id == challenge_id)
        )
        is None
    )


def test_scoring_rewards_settlement_and_staff_reads_end_to_end(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    """Exercise final responses, blocked readiness, awards, and staff HTTP reads."""
    client = _client_for(integration_session, _teacher(profile_identity))
    first, first_identity, first_inbox, _, _ = _scoring_scenario(
        integration_session, profile_identity
    )
    assert first_identity is not None
    student_id = first_identity.student_id
    group_id = first.learning_group_id
    first_date = first.challenge_date
    cases = [(first, "correct", 10, 1)]

    _assert_challenge_unscored(integration_session, first.id)
    open_result = client.post(f"/api/v1/challenges/{first.id}/settle")
    assert open_result.status_code == 409
    assert open_result.json() == {"detail": "challenge_not_settleable"}

    # The original receipt is still processing when closure occurs. Its immutable
    # receipt time remains in-window, so it blocks until the real processor accepts it.
    _close_challenge(integration_session, first)
    blocked = client.post(f"/api/v1/challenges/{first.id}/settle")
    assert blocked.status_code == 409
    assert blocked.json() == {"detail": "settlement_not_ready"}
    _assert_challenge_unscored(integration_session, first.id)
    assert (
        integration_session.scalar(
            select(MessageOutbox.id).where(
                MessageOutbox.challenge_id == first.id,
                MessageOutbox.event_type == "private_correct_congratulations",
            )
        )
        is None
    )
    assert first_inbox.claim_token is not None
    processing_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    first_processing = process_poll_answer_claim(
        processing_sessions,
        Settings(
            _env_file=None,
            telegram_webhook_bot_id=int(first_inbox.provider_account_id),
        ),
        InboundClaim(first_inbox.id, first_inbox.claim_token),
    )
    integration_session.expire(first_inbox)
    assert first_processing.disposition == "accepted"
    assert first_processing.is_correct is True
    first_settled = client.post(f"/api/v1/challenges/{first.id}/settle")
    assert first_settled.status_code == 201, first_settled.json()
    assert (
        integration_session.scalar(
            select(MessageOutbox.id).where(
                MessageOutbox.challenge_id == first.id,
                MessageOutbox.event_type == "private_correct_congratulations",
            )
        )
        is None
    )
    assert client.post(f"/api/v1/challenges/{first.id}/settle").status_code == 200
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(MessageOutbox)
            .where(
                MessageOutbox.challenge_id == first.id,
                MessageOutbox.student_id == student_id,
                MessageOutbox.event_type == "private_correct_congratulations",
            )
        )
        == 0
    )

    def create_case(day: int, *, correct: bool = True, **options):
        challenge, identity, inbox, _, _ = _scoring_scenario(
            integration_session,
            profile_identity,
            learning_group_id=group_id,
            eligible_student_id=student_id,
            challenge_date=first_date + timedelta(days=day),
            option_ids=[0] if correct else [1],
            persistent_ids=["stable-first"] if correct else ["stable-second"],
            **options,
        )
        assert identity is not None or options.get("link_identity") is False
        _assert_challenge_unscored(integration_session, challenge.id)
        return challenge, identity, inbox

    incorrect, _, incorrect_inbox = create_case(1, correct=False)
    incorrect_result = _process_scoring(integration_session, incorrect_inbox)
    assert incorrect_result.disposition == "accepted"
    assert incorrect_result.is_correct is False
    _close_challenge(integration_session, incorrect)
    assert client.post(f"/api/v1/challenges/{incorrect.id}/settle").status_code == 201
    cases.append((incorrect, "incorrect", 0, 1))

    changed, _, changed_inbox = create_case(2, correct=False)
    changed_payload = dict(changed_inbox.normalized_payload)
    assert _process_scoring(integration_session, changed_inbox).is_correct is False
    corrected_inbox = _add_poll_answer(
        integration_session,
        changed_inbox,
        payload_template=changed_payload,
        sequence=78,
        option_ids=[0],
        persistent_ids=["stable-first"],
    )
    corrected = _process_scoring(integration_session, corrected_inbox)
    assert corrected.disposition == "accepted"
    assert corrected.is_correct is True
    _close_challenge(integration_session, changed)
    assert client.post(f"/api/v1/challenges/{changed.id}/settle").status_code == 201
    cases.append((changed, "correct", 10, 2))

    withdrawn, _, answer_inbox = create_case(3)
    withdrawal_payload = dict(answer_inbox.normalized_payload)
    assert _process_scoring(integration_session, answer_inbox).is_correct is True
    withdrawal_inbox = _add_poll_answer(
        integration_session,
        answer_inbox,
        payload_template=withdrawal_payload,
        sequence=78,
        option_ids=[],
        persistent_ids=[],
    )
    assert _process_scoring(integration_session, withdrawal_inbox).disposition == (
        "accepted"
    )
    _close_challenge(integration_session, withdrawn)
    assert client.post(f"/api/v1/challenges/{withdrawn.id}/settle").status_code == 201
    cases.append((withdrawn, "retracted", 0, 2))

    for day in range(4, 7):
        correct, _, correct_inbox = create_case(day)
        assert _process_scoring(integration_session, correct_inbox).is_correct is True
        _close_challenge(integration_session, correct)
        assert client.post(f"/api/v1/challenges/{correct.id}/settle").status_code == 201
        cases.append((correct, "correct", 10, 1))

    missing, missing_identity, missing_inbox = create_case(
        7, link_identity=False, extra_participants=1
    )
    assert missing_identity is None
    assert _process_scoring(integration_session, missing_inbox).disposition == (
        "rejected"
    )
    _close_challenge(integration_session, missing)
    assert client.post(f"/api/v1/challenges/{missing.id}/settle").status_code == 201
    cases.append((missing, "unanswered", 0, 0))

    # Verify every participant row and its immutable current/history evidence.
    for challenge, expected_outcome, expected_points, expected_history_count in cases:
        settlement = integration_session.scalar(
            select(ChallengeScoreSettlement).where(
                ChallengeScoreSettlement.challenge_id == challenge.id
            )
        )
        assert settlement is not None
        ledger = integration_session.scalars(
            select(PointTransaction).where(
                PointTransaction.settlement_id == settlement.id
            )
        ).all()
        main_ledger = next(row for row in ledger if row.student_id == student_id)
        assert (main_ledger.outcome, main_ledger.points) == (
            expected_outcome,
            expected_points,
        )
        response = integration_session.scalar(
            select(ChallengeResponse).where(
                ChallengeResponse.challenge_id == challenge.id,
                ChallengeResponse.student_id == student_id,
            )
        )
        history = integration_session.scalars(
            select(ChallengeResponseHistory)
            .where(
                ChallengeResponseHistory.challenge_id == challenge.id,
                ChallengeResponseHistory.student_id == student_id,
            )
            .order_by(
                ChallengeResponseHistory.recorded_at,
                ChallengeResponseHistory.id,
            )
        ).all()
        if expected_outcome == "unanswered":
            assert len(ledger) == 2
            assert response is None
            assert history == []
            assert main_ledger.final_response_id is None
            assert main_ledger.final_response_history_id is None
        else:
            assert len(ledger) == 1
            assert response is not None
            assert main_ledger.final_response_id == response.id
            assert len(history) == expected_history_count
            assert main_ledger.final_response_history_id == history[-1].id
            assert response.status == (
                "retracted" if expected_outcome == "retracted" else "answered"
            )
            assert history[-1].action == response.status
            assert history[-1].inbound_update_id == response.last_inbound_update_id

        if expected_outcome in {"retracted", "unanswered"}:
            # Private intents are outcome-specific: a withdrawn or absent final
            # answer must not produce either a solution or reward notification.
            assert (
                integration_session.scalar(
                    select(func.count())
                    .select_from(MessageOutbox)
                    .where(
                        MessageOutbox.challenge_id == challenge.id,
                        MessageOutbox.student_id == student_id,
                        MessageOutbox.event_type.in_(
                            (
                                "private_incorrect_explanation",
                                "private_correct_congratulations",
                            )
                        ),
                    )
                )
                == 0
            )

    # The fifth distinct correct settlement awards the group milestone; only correct
    # outcomes award Daily Star, with no badge bonus points.
    group_badges = integration_session.scalars(
        select(StudentBadge)
        .where(
            StudentBadge.learning_group_id == group_id,
            StudentBadge.student_id == student_id,
        )
        .order_by(StudentBadge.badge_code, StudentBadge.awarded_at)
    ).all()
    assert sum(item.badge_code == "daily_star" for item in group_badges) == 5
    assert sum(item.badge_code == "maths_explorer" for item in group_badges) == 1

    first_settlement = integration_session.scalar(
        select(ChallengeScoreSettlement).where(
            ChallengeScoreSettlement.challenge_id == first.id
        )
    )
    assert first_settlement is not None
    first_ledger = integration_session.scalars(
        select(PointTransaction)
        .where(PointTransaction.settlement_id == first_settlement.id)
        .order_by(PointTransaction.student_id)
    ).all()
    first_ledger_snapshot = [
        (row.id, row.student_id, row.outcome, row.points, row.created_at)
        for row in first_ledger
    ]
    settlement_snapshot = (
        first_settlement.id,
        first_settlement.challenge_id,
        first_settlement.provider_poll_association_id,
        first_settlement.policy_version,
        first_settlement.effective_cutoff,
        first_settlement.participant_count,
        first_settlement.answered_count,
        first_settlement.correct_count,
        first_settlement.settled_at,
    )
    response_snapshot = integration_session.execute(
        select(
            ChallengeResponse.id,
            ChallengeResponse.status,
            ChallengeResponse.selected_question_option_id,
            ChallengeResponse.last_inbound_update_id,
            ChallengeResponse.received_at,
            ChallengeResponse.updated_at,
        ).where(ChallengeResponse.challenge_id == first.id)
    ).all()
    history_snapshot = integration_session.execute(
        select(
            ChallengeResponseHistory.id,
            ChallengeResponseHistory.challenge_response_id,
            ChallengeResponseHistory.inbound_update_id,
            ChallengeResponseHistory.action,
            ChallengeResponseHistory.selected_question_option_id,
            ChallengeResponseHistory.received_at,
            ChallengeResponseHistory.recorded_at,
        ).where(ChallengeResponseHistory.challenge_id == first.id)
    ).all()
    badge_snapshot = [
        (row.id, row.badge_code, row.triggering_settlement_id, row.awarded_at)
        for row in group_badges
    ]
    retry = client.post(f"/api/v1/challenges/{first.id}/settle")
    assert retry.status_code == 200
    assert retry.json()["settlement_id"] == str(first_settlement.id)
    assert integration_session.scalar(
        select(func.count())
        .select_from(PointTransaction)
        .where(PointTransaction.settlement_id == first_settlement.id)
    ) == len(first_ledger_snapshot)
    retry_settlement = integration_session.scalar(
        select(ChallengeScoreSettlement).where(
            ChallengeScoreSettlement.challenge_id == first.id
        )
    )
    assert retry_settlement is not None
    assert (
        retry_settlement.id,
        retry_settlement.challenge_id,
        retry_settlement.provider_poll_association_id,
        retry_settlement.policy_version,
        retry_settlement.effective_cutoff,
        retry_settlement.participant_count,
        retry_settlement.answered_count,
        retry_settlement.correct_count,
        retry_settlement.settled_at,
    ) == settlement_snapshot
    retry_ledger = integration_session.scalars(
        select(PointTransaction)
        .where(PointTransaction.settlement_id == first_settlement.id)
        .order_by(PointTransaction.student_id)
    ).all()
    assert [
        (row.id, row.student_id, row.outcome, row.points, row.created_at)
        for row in retry_ledger
    ] == first_ledger_snapshot
    assert (
        integration_session.execute(
            select(
                ChallengeResponse.id,
                ChallengeResponse.status,
                ChallengeResponse.selected_question_option_id,
                ChallengeResponse.last_inbound_update_id,
                ChallengeResponse.received_at,
                ChallengeResponse.updated_at,
            ).where(ChallengeResponse.challenge_id == first.id)
        ).all()
        == response_snapshot
    )
    assert (
        integration_session.execute(
            select(
                ChallengeResponseHistory.id,
                ChallengeResponseHistory.challenge_response_id,
                ChallengeResponseHistory.inbound_update_id,
                ChallengeResponseHistory.action,
                ChallengeResponseHistory.selected_question_option_id,
                ChallengeResponseHistory.received_at,
                ChallengeResponseHistory.recorded_at,
            ).where(ChallengeResponseHistory.challenge_id == first.id)
        ).all()
        == history_snapshot
    )
    assert [
        (row.id, row.badge_code, row.triggering_settlement_id, row.awarded_at)
        for row in integration_session.scalars(
            select(StudentBadge)
            .where(StudentBadge.learning_group_id == group_id)
            .order_by(StudentBadge.badge_code, StudentBadge.awarded_at)
        ).all()
    ] == badge_snapshot

    # A second group settlement for the same student cannot bleed into this scope.
    other, other_identity, other_inbox, _, _ = _scoring_scenario(
        integration_session,
        profile_identity,
        eligible_student_id=student_id,
        challenge_date=first_date,
    )
    assert other_identity is not None
    assert other.learning_group_id != group_id
    _assert_challenge_unscored(integration_session, other.id)
    assert _process_scoring(integration_session, other_inbox).is_correct is True
    _close_challenge(integration_session, other)
    assert client.post(f"/api/v1/challenges/{other.id}/settle").status_code == 201

    leaderboard = client.get(f"/api/v1/groups/{group_id}/leaderboard")
    progress = client.get(f"/api/v1/groups/{group_id}/students/{student_id}/progress")
    assert leaderboard.status_code == progress.status_code == 200
    entries = leaderboard.json()["entries"]
    assert len(entries) == 2
    assert (
        entries[0]["student_id"],
        entries[0]["total_points"],
        entries[0]["rank"],
    ) == (
        str(student_id),
        50,
        1,
    )
    assert entries[0]["badge_counts"] == {"daily_star": 5, "maths_explorer": 1}
    assert (entries[1]["total_points"], entries[1]["rank"]) == (0, 2)
    assert entries[1]["badge_counts"] == {"daily_star": 0, "maths_explorer": 0}
    assert progress.json() == {
        "learning_group_id": str(group_id),
        "student_id": str(student_id),
        "display_name": entries[0]["display_name"],
        "settled_challenges_count": 8,
        "answered_count": 6,
        "correct_count": 5,
        "incorrect_count": 1,
        "retracted_count": 1,
        "no_response_count": 1,
        "unanswered_count": 2,
        "answer_rate": 75.0,
        "correctness_rate": 83.3,
        "total_points": 50,
        "badge_counts": {"daily_star": 5, "maths_explorer": 1},
    }
    response_text = f"{leaderboard.json()} {progress.json()}"
    for forbidden in (
        "is_correct",
        "selected_option",
        "provider_account_id",
        "provider_poll_id",
        "normalized_payload",
    ):
        assert forbidden not in response_text

    # The actual routes allow Admin and the owning Teacher, reject another Teacher,
    # and scope aggregates and awards to each historical group.
    assert (
        _client_for(integration_session, _admin(profile_identity))
        .get(f"/api/v1/groups/{group_id}/leaderboard")
        .status_code
        == 200
    )
    denied = _client_for(integration_session, _teacher(UUID(int=0))).get(
        f"/api/v1/groups/{group_id}/leaderboard"
    )
    assert denied.status_code == 404
    other_progress = client.get(
        f"/api/v1/groups/{other.learning_group_id}/students/{student_id}/progress"
    )
    assert other_progress.status_code == 200
    assert other_progress.json()["total_points"] == 10
    assert other_progress.json()["badge_counts"] == {
        "daily_star": 1,
        "maths_explorer": 0,
    }
    assert progress.json()["total_points"] == 50


def test_participation_settlement_delivers_both_badges_in_deterministic_order(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_time = now - timedelta(minutes=30)
    receipt_time = now - timedelta(minutes=20)
    first_challenge = None
    student_id = None
    group_id = None
    last_identity = None
    last_event = None

    for index in range(5):
        challenge, identity, inbox, _, _ = _scoring_scenario(
            integration_session,
            profile_identity,
            lifecycle_policy_version="participation-v1",
            publication_at=publication_time,
            receipt_at=receipt_time,
            identity_verified_at=publication_time - timedelta(minutes=1),
            answer_revision_minutes=1,
            learning_group_id=group_id,
            eligible_student_id=student_id,
            challenge_date=(
                first_challenge.challenge_date + timedelta(days=index)
                if first_challenge is not None
                else None
            ),
        )
        assert identity is not None
        if first_challenge is None:
            first_challenge = challenge
            student_id = identity.student_id
            group_id = challenge.learning_group_id
        assert identity.student_id == student_id
        assert _process_scoring(integration_session, inbox).is_correct is True
        response_history = integration_session.scalar(
            select(ChallengeResponseHistory).where(
                ChallengeResponseHistory.challenge_id == challenge.id
            )
        )
        assert response_history is not None
        integration_session.add(
            ChallengeResponseFinalization(
                challenge_id=challenge.id,
                student_id=student_id,
                first_valid_received_at=response_history.received_at,
                revision_deadline_at=(
                    response_history.received_at + timedelta(minutes=1)
                ),
                outcome="answered",
                final_response_history_id=response_history.id,
                lifecycle_policy_version="participation-v1",
            )
        )
        integration_session.flush()
        _close_challenge(integration_session, challenge)
        settlement_sessions = sessionmaker(
            bind=integration_session.connection(),
            class_=Session,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        with settlement_sessions() as settlement_session:
            settled = settle_challenge(
                settlement_session, _teacher(profile_identity), challenge.id
            )
        assert settled.created is True
        if index == 4:
            last_identity = identity
            last_event = integration_session.scalar(
                select(MessageOutbox).where(
                    MessageOutbox.challenge_id == challenge.id,
                    MessageOutbox.student_id == student_id,
                    MessageOutbox.event_type == "private_correct_congratulations",
                )
            )

    assert last_identity is not None and last_event is not None
    assert last_event.finalization_id is not None
    expected_text = (
        "Congratulations! You earned 10 points. You also earned: "
        "Daily Star, Maths Explorer."
    )
    assert last_event.payload["text"] == expected_text

    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    claimed = _claim_telegram_private_message(
        sessions,
        _PrivateMessageCandidate(last_event.id, last_event.challenge_id, student_id),
    )
    assert claimed is not None
    assert claimed.request.text == expected_text
    transport = _InboundFlowTelegramTransport(
        bot_id=int(last_identity.provider_account_id)
    )
    settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_bot_token="123456789:abcdefghijklmnopqrstuvwxyzABCDEFGH",
        telegram_webhook_bot_id=int(last_identity.provider_account_id),
    )
    provider = TelegramMessagingProvider(
        settings, sessions, TelegramBotClient(settings, transport)
    )
    result = _run_provider(
        provider.send_private_message(
            claimed.request, dispatch_context=claimed.dispatch_context
        )
    )
    _record_success(sessions, claimed.event.id, result)
    integration_session.expire(last_event)
    assert last_event.delivery_status == "sent"
    assert transport.methods == ["getMe", "sendMessage"]
    assert transport.bodies[-1] == {
        "chat_id": int(last_identity.provider_user_id),
        "text": expected_text,
    }
