"""Guarded PostgreSQL coverage for DC-67 resolution and DC-69 flow validation."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from threading import Barrier, Event, get_ident
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import Engine, event, func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker, with_loader_criteria

from app.core.config import Settings
from app.modules.challenges.lifecycle_service import (
    close_due_participation_challenges,
    close_published_challenge_in_session,
)
from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.messaging import finalization_service
from app.modules.messaging.contracts import (
    ClosePollResult,
    PollOption,
    PublishPollRequest,
    PublishPollResult,
)
from app.modules.messaging.dispatcher import (
    _apply_success_in_session,
    _claim_telegram_group_message,
    _claim_telegram_private_message,
    _GroupMessageCandidate,
    _PrivateMessageCandidate,
    _record_failure,
    _record_success,
    _run_provider,
    dispatch_telegram_outbox_events,
)
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError
from app.modules.messaging.finalization_service import finalize_due_response_evidence
from app.modules.messaging.identity_models import (
    StudentExternalIdentity,
    StudentIdentityLinkRequest,
)
from app.modules.messaging.identity_service import (
    issue_telegram_link,
    process_private_start_claim,
)
from app.modules.messaging.inbound_repository import (
    InboundClaim,
    acquire_provider_sequence_lock,
    claim_due_inbound_updates,
    persist_inbound_update,
)
from app.modules.messaging.lifecycle_service import process_poll_state_claim
from app.modules.messaging.models import (
    ChallengeResponse,
    ChallengeResponseFinalization,
    ChallengeResponseHistory,
    MessageOutbox,
    MessagingInboundUpdate,
    ProviderPollAssociation,
    ProviderPollClosureEvidence,
)
from app.modules.messaging.providers.telegram import (
    TelegramMessagingProvider,
    _encode_reference,
    _PollReference,
)
from app.modules.messaging.repository import claim_due_events
from app.modules.messaging.response_resolution import resolve_poll_answer_in_session
from app.modules.messaging.response_service import (
    process_poll_answer_claim,
    process_poll_answer_in_session,
)
from app.modules.messaging.telegram_client import (
    TelegramBotClient,
    TelegramHttpResponse,
)
from app.modules.messaging.telegram_webhook import normalize_telegram_update
from app.modules.questions.models import QuestionOption
from app.modules.telegram_groups.models import TelegramGroupMapping
from tests.integration_support.outbox import challenge_scoped_sessionmaker

pytestmark = pytest.mark.integration

_BOT_ID = 9_100_000_123
_ACCOUNT_ID = str(_BOT_ID)


def _settings() -> Settings:
    return Settings(_env_file=None, telegram_webhook_bot_id=_BOT_ID)


def _make_scenario(
    session: Session,
    profile_id: UUID,
    *,
    participant: bool = True,
    extra_participants: int = 0,
    account_id: str = _ACCOUNT_ID,
    bot_id: int = _BOT_ID,
    option_ids: list[int] | None = None,
    persistent_ids: list[str] | None = None,
    with_association: bool = True,
    receipt_at: datetime | None = None,
    challenge_status: str = "published",
    closed_at: datetime | None = None,
    revoked_at: datetime | None = None,
    receipt_at_deadline: bool = False,
    identity_verified_at: datetime | None = None,
    payload_provider_user_id: str | None = None,
    link_identity: bool = True,
    challenge_id: UUID | None = None,
    publication_at: datetime | None = None,
    learning_group_id: UUID | None = None,
    eligible_student_id: UUID | None = None,
    eligible_display_name_snapshot: str = "DC67 eligible student",
    challenge_date: date | None = None,
    lifecycle_policy_version: str = "legacy-current-v1",
    poll_duration_minutes: int = 240,
    answer_revision_minutes: int = 5,
    participation_threshold_percent: int = 60,
    participation_evaluation_delay_minutes: int = 60,
    early_completion_threshold_percent: int = 100,
    explanation: str | None = None,
) -> tuple[
    Challenge,
    StudentExternalIdentity | None,
    MessagingInboundUpdate,
    UUID,
    UUID,
]:
    now = session.scalar(select(func.clock_timestamp()))
    poll_id = f"dc67-{uuid4().hex}"
    chat_id = -(10_000_000_000 + uuid4().int % 1_000_000_000)
    grade_id = session.scalar(
        text("SELECT id FROM academic_classes WHERE grade_level=3 LIMIT 1")
    )
    group_id = learning_group_id or session.scalar(
        text(
            "INSERT INTO learning_groups(name,owner_user_profile_id) "
            "VALUES (:name,:owner) RETURNING id"
        ),
        {"name": f"DC67 {uuid4()}", "owner": profile_id},
    )
    subject_id = session.scalar(
        text("INSERT INTO subjects(name) VALUES (:name) RETURNING id"),
        {"name": f"DC67 {uuid4()}"},
    )
    topic_id = session.scalar(
        text(
            "INSERT INTO topics(subject_id,name) VALUES (:subject,:name) RETURNING id"
        ),
        {"subject": subject_id, "name": f"DC67 {uuid4()}"},
    )
    question = session.scalar(
        text(
            "INSERT INTO questions(topic_id,academic_class_id,question_text,"
            "difficulty,status) VALUES (:topic,:grade,'Synthetic poll question',"
            "'easy','draft') RETURNING id"
        ),
        {"topic": topic_id, "grade": grade_id},
    )
    if explanation is not None:
        session.execute(
            text("UPDATE questions SET explanation=:explanation WHERE id=:id"),
            {"explanation": explanation, "id": question},
        )
    first_option = uuid4()
    second_option = uuid4()
    session.execute(
        text(
            "INSERT INTO question_options "
            "(id,question_id,option_text,display_order,is_correct) "
            "VALUES (:first,:question,'First',1,true), "
            "(:second,:question,'Second',2,false)"
        ),
        {"first": first_option, "second": second_option, "question": question},
    )
    session.execute(
        text("UPDATE questions SET status='in_review' WHERE id=:id"), {"id": question}
    )
    session.execute(
        text("UPDATE questions SET status='published' WHERE id=:id"), {"id": question}
    )
    if eligible_student_id is None:
        eligible_student_id = uuid4()
        session.execute(
            text(
                "INSERT INTO students(id,display_name,academic_class_id) "
                "VALUES (:id,'DC67 eligible student',:grade)"
            ),
            {"id": eligible_student_id, "grade": grade_id},
        )
    linked_student_id = eligible_student_id
    if not participant:
        linked_student_id = uuid4()
        session.execute(
            text(
                "INSERT INTO students(id,display_name,academic_class_id) "
                "VALUES (:id,'DC67 nonparticipant',:grade)"
            ),
            {"id": linked_student_id, "grade": grade_id},
        )
    policy_settings = (
        {
            "poll_duration_minutes": poll_duration_minutes,
            "answer_revision_minutes": answer_revision_minutes,
            "participation_threshold_percent": participation_threshold_percent,
            "participation_evaluation_delay_minutes": (
                participation_evaluation_delay_minutes
            ),
            "private_explanation_delay_minutes": 60,
            "early_completion_threshold_percent": early_completion_threshold_percent,
        }
        if lifecycle_policy_version == "participation-v1"
        else {}
    )
    challenge = Challenge(
        id=challenge_id,
        learning_group_id=group_id,
        question_id=question,
        created_by_user_profile_id=profile_id,
        challenge_date=challenge_date or date.today(),
        time_zone="Asia/Kolkata",
        closes_at=now + timedelta(days=1),
        lifecycle_policy_version=lifecycle_policy_version,
        **policy_settings,
    )
    session.add(challenge)
    session.flush()
    session.add(
        ChallengeParticipant(
            challenge_id=challenge.id,
            student_id=eligible_student_id,
            display_name_snapshot=eligible_display_name_snapshot,
            grade_level_snapshot=3,
        )
    )
    for index in range(extra_participants):
        extra_student_id = uuid4()
        session.execute(
            text(
                "INSERT INTO students (id,display_name,academic_class_id) "
                "VALUES (:id,:name,:grade)"
            ),
            {
                "id": extra_student_id,
                "name": f"DC67 extra synthetic student {index + 1}",
                "grade": grade_id,
            },
        )
        session.add(
            ChallengeParticipant(
                challenge_id=challenge.id,
                student_id=extra_student_id,
                display_name_snapshot=f"DC67 extra synthetic student {index + 1}",
                grade_level_snapshot=3,
            )
        )
    session.flush()
    challenge.published_at = publication_at or now - timedelta(minutes=5)
    challenge.status = "published"
    if lifecycle_policy_version == "participation-v1":
        participant_count = extra_participants + 1
        challenge.closes_at = challenge.published_at + timedelta(
            minutes=poll_duration_minutes
        )
        challenge.eligible_participant_count = participant_count
        challenge.participation_required_count = (
            participant_count * participation_threshold_percent + 99
        ) // 100
        challenge.early_completion_required_count = (
            participant_count * early_completion_threshold_percent + 99
        ) // 100
    session.flush()
    session.execute(text("SET CONSTRAINTS trg_challenge_participants_sealed IMMEDIATE"))
    session.execute(text("SET CONSTRAINTS trg_challenge_participants_sealed DEFERRED"))
    if challenge_status == "closed":
        challenge.status = "closed"
        challenge.closed_at = closed_at or now + timedelta(seconds=10)
    session.flush()

    request = PublishPollRequest(
        challenge_id=challenge.id,
        learning_group_id=group_id,
        question_id=question,
        question_text="Synthetic poll question",
        options=(
            PollOption(option_id=first_option, text="First", display_order=1),
            PollOption(option_id=second_option, text="Second", display_order=2),
        ),
        idempotency_key=f"dc67:{uuid4()}",
    )
    reference = _encode_reference(
        _PollReference(bot_id, chat_id, challenge.id, 71, poll_id)
    )
    publication = MessageOutbox(
        challenge_id=challenge.id,
        event_type="challenge_published",
        idempotency_key=request.idempotency_key,
        payload=request.model_dump(mode="json"),
        delivery_status="processing",
        attempt_count=1,
        claimed_at=now,
    )
    session.add(publication)
    session.flush()
    result = PublishPollResult(
        poll_reference=reference,
        provider="telegram",
        provider_account_id=account_id,
        provider_poll_id=poll_id,
        provider_chat_id=str(chat_id),
        provider_message_id="71",
        option_id_order=(first_option, second_option),
        provider_option_id_map={
            "stable-first": first_option,
            "stable-second": second_option,
        },
    )
    if with_association:
        _apply_success_in_session(session, publication, result)
    else:
        publication.delivery_status = "sent"
        publication.claimed_at = None
        publication.sent_at = now
        publication.provider_reference = reference

    mapping = None
    if (
        session.scalar(
            text(
                "SELECT id FROM telegram_group_mappings "
                "WHERE learning_group_id=:group_id"
            ),
            {"group_id": group_id},
        )
        is None
    ):
        mapping = TelegramGroupMapping(
            learning_group_id=group_id,
            telegram_chat_id=chat_id,
            registration_status="active",
            registered_by_user_profile_id=profile_id,
        )
        session.add(mapping)
    identity = None
    if link_identity:
        identity = StudentExternalIdentity(
            student_id=linked_student_id,
            provider="telegram",
            provider_account_id=account_id,
            provider_user_id=str(7_000_000_000 + uuid4().int % 1_000_000_000),
            status="active",
            verified_at=identity_verified_at or now - timedelta(minutes=10),
        )
        session.add(identity)
        session.flush()
        if revoked_at is not None:
            identity.status = "revoked"
            identity.revoked_at = revoked_at
            identity.revoked_by_user_profile_id = profile_id
            session.flush()

    received_at = challenge.closes_at if receipt_at_deadline else receipt_at or now
    inbound = MessagingInboundUpdate(
        provider="telegram",
        provider_account_id=account_id,
        provider_update_id=f"dc67-{uuid4()}",
        provider_sequence=77,
        sequence_epoch=0,
        event_kind="poll_answer",
        normalized_payload={
            "poll_id": poll_id,
            "provider_user_id": payload_provider_user_id
            or (identity.provider_user_id if identity is not None else "7000000001"),
            "option_ids": [0] if option_ids is None else option_ids,
            "option_persistent_ids": (
                ["stable-first"] if persistent_ids is None else persistent_ids
            ),
        },
        status="processing",
        attempt_count=1,
        received_at=received_at,
        available_at=received_at,
        claimed_at=now,
        lease_expires_at=now + timedelta(minutes=5),
        claim_token=uuid4(),
    )
    session.add(inbound)
    session.flush()
    if with_association and mapping is not None:
        mapping.telegram_chat_id = -(20_000_000_000 + uuid4().int % 1_000_000_000)
        session.flush()
    return challenge, identity, inbound, first_option, second_option


def _resolve(session: Session, inbox: MessagingInboundUpdate):
    assert inbox.claim_token is not None
    return resolve_poll_answer_in_session(
        session,
        Settings(
            _env_file=None,
            telegram_webhook_bot_id=int(inbox.provider_account_id),
        ),
        InboundClaim(inbox.id, inbox.claim_token),
    )


def _process(session: Session, inbox: MessagingInboundUpdate):
    assert inbox.claim_token is not None
    return process_poll_answer_in_session(
        session,
        Settings(
            _env_file=None,
            telegram_webhook_bot_id=int(inbox.provider_account_id),
        ),
        InboundClaim(inbox.id, inbox.claim_token),
    )


def _assert_no_private_outbox_events(
    session: Session, challenge_id: UUID, student_ids: tuple[UUID, ...]
) -> None:
    event_id = session.scalar(
        select(MessageOutbox.id).where(
            MessageOutbox.challenge_id == challenge_id,
            MessageOutbox.student_id.in_(student_ids),
            MessageOutbox.event_type.in_(
                (
                    "private_incorrect_explanation",
                    "private_correct_congratulations",
                )
            ),
        )
    )
    assert event_id is None


def _scoring_evidence_snapshot(session: Session, challenge_id: UUID) -> tuple:
    from app.modules.scoring.models import ChallengeScoreSettlement, PointTransaction

    return (
        session.scalar(
            select(ChallengeScoreSettlement.id).where(
                ChallengeScoreSettlement.challenge_id == challenge_id
            )
        ),
        session.scalar(
            select(func.count())
            .select_from(PointTransaction)
            .where(PointTransaction.challenge_id == challenge_id)
        ),
    )


class _InboundFlowTelegramTransport:
    """Synthetic Bot API responses for the DC-69 composite database flow."""

    def __init__(
        self,
        bot_id: int = _BOT_ID,
        *,
        on_send_message=None,
        fail_send_message: bool = False,
    ) -> None:
        self.bot_id = bot_id
        self.methods: list[str] = []
        self.bodies: list[dict[str, object] | None] = []
        self.poll_id = f"dc69-{uuid4().hex}"
        self.on_send_message = on_send_message
        self.fail_send_message = fail_send_message

    def post_json(
        self,
        url: str,
        *,
        timeout_seconds: int,
        follow_redirects: bool,
        json_body: dict[str, object] | None = None,
    ) -> TelegramHttpResponse:
        del timeout_seconds
        assert follow_redirects is False
        method = url.rsplit("/", 1)[-1]
        self.methods.append(method)
        self.bodies.append(json_body)
        if method == "getMe":
            result: dict[str, object] = {
                "id": self.bot_id,
                "is_bot": True,
                "username": "daily_challenge_test_bot",
            }
        elif method == "sendPoll" and json_body is not None:
            result = {
                "message_id": 71,
                "chat": {"id": json_body["chat_id"]},
                "poll": {
                    "id": self.poll_id,
                    "options": [
                        {"persistent_id": "dc69-option-first"},
                        {"persistent_id": "dc69-option-second"},
                    ],
                },
            }
        elif method == "sendMessage" and json_body is not None:
            if self.on_send_message is not None:
                self.on_send_message()
            if self.fail_send_message:
                return TelegramHttpResponse(
                    status_code=429,
                    headers={"Content-Type": "application/json"},
                    body=(
                        b'{"ok":false,"error_code":429,"parameters":{"retry_after":30}}'
                    ),
                )
            result = {
                "message_id": 72,
                "chat": {"id": json_body["chat_id"]},
            }
        else:
            raise AssertionError("unexpected mocked Telegram method")
        return TelegramHttpResponse(
            status_code=200,
            headers={"Content-Type": "application/json"},
            body=json.dumps({"ok": True, "result": result}).encode(),
        )


def _claim_and_deliver_group_message(
    sessions: sessionmaker[Session],
    provider: TelegramMessagingProvider,
    *,
    event_id: UUID,
    challenge_id: UUID,
    learning_group_id: UUID,
) -> bool:
    claimed = _claim_telegram_group_message(
        sessions,
        _GroupMessageCandidate(event_id, challenge_id, learning_group_id),
    )
    if claimed is None:
        return False
    try:
        result = _run_provider(
            provider.send_group_message(
                claimed.request,
                dispatch_context=claimed.dispatch_context,
            )
        )
    except MessagingProviderError as error:
        _record_failure(sessions, claimed.event.id, error)
    else:
        _record_success(sessions, claimed.event.id, result)
    return True


def test_dc69_link_publication_and_response_flow_uses_mocked_transport(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    challenge, identity, template_inbox, first_option, second_option = _make_scenario(
        integration_session,
        profile_identity,
        with_association=False,
        link_identity=False,
    )
    assert identity is None
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    )
    assert student_id is not None

    # All service sessions join the rollback-only integration transaction through
    # savepoints. Commits inside the services therefore remain isolated to this test.
    connection = integration_session.connection()
    sessions = challenge_scoped_sessionmaker(
        bind=connection,
        challenge_id=challenge.id,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_bot_token=SecretStr(
            f"{_BOT_ID}:dc69synthetictokenabcdefghijklmnopqrstuvwxyz"
        ),
        telegram_bot_username="daily_challenge_test_bot",
        telegram_webhook_enabled=True,
        telegram_webhook_bot_id=_BOT_ID,
        telegram_webhook_secret_current=SecretStr("B" * 43),
        telegram_link_token_pepper=SecretStr("A" * 43),
        telegram_link_token_pepper_version="dc69-v1",
    )

    with sessions() as session:
        issued = issue_telegram_link(
            session,
            settings,
            student_id=student_id,
            admin_profile_id=profile_identity,
        )
    link_token = issued.deep_link.partition("?start=")[2]
    assert link_token

    publication = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_published",
        )
    )
    assert publication is not None
    publication.delivery_status = "pending"
    publication.attempt_count = 0
    publication.claimed_at = None
    publication.sent_at = None
    publication.provider_reference = None
    integration_session.delete(template_inbox)
    integration_session.flush()

    transport = _InboundFlowTelegramTransport()
    provider = TelegramMessagingProvider(
        settings,
        sessions,
        TelegramBotClient(settings, transport),
    )
    assert dispatch_telegram_outbox_events(sessions, provider) == 1
    assert transport.methods == ["getMe", "sendPoll"]
    association = integration_session.scalar(
        select(ProviderPollAssociation).where(
            ProviderPollAssociation.publication_outbox_id == publication.id
        )
    )
    integration_session.expire(publication)
    assert association is not None
    assert association.provider_poll_id == transport.poll_id
    assert publication.provider_reference is not None

    def receive(update: dict[str, object]):
        normalized = normalize_telegram_update(update, settings)
        assert normalized is not None
        with sessions() as session:
            result = persist_inbound_update(session, settings, normalized)
            session.commit()
            return result

    def next_claim(event_kind: str) -> InboundClaim:
        claims = claim_due_inbound_updates(
            sessions,
            provider_account_id=_ACCOUNT_ID,
            limit=10,
            lease_seconds=300,
            event_kind=event_kind,
        )
        assert len(claims) == 1
        return claims[0]

    adult_telegram_user_id = 7_000_000_999
    private_update = {
        "update_id": 720_000_000,
        "message": {
            "message_id": 1,
            "from": {"id": adult_telegram_user_id, "is_bot": False},
            "chat": {"id": adult_telegram_user_id, "type": "private"},
            "text": f"/start {link_token}",
        },
    }
    private_receipt = receive(private_update)
    assert private_receipt.accepted and not private_receipt.duplicate
    assert receive(private_update).duplicate
    poll_update = {
        "update_id": 720_000_010,
        "poll_answer": {
            "poll_id": transport.poll_id,
            "user": {"id": adult_telegram_user_id, "is_bot": False},
            "option_ids": [0],
            "option_persistent_ids": ["dc69-option-first"],
        },
    }
    assert receive(poll_update).accepted
    assert receive(poll_update).duplicate
    first_attempt = process_poll_answer_claim(
        sessions, settings, next_claim("poll_answer")
    )
    assert first_attempt.disposition == "deferred"
    private_claim = next_claim("private_identity_start")
    assert process_private_start_claim(sessions, settings, private_claim)

    linked_identity = integration_session.scalar(
        select(StudentExternalIdentity).where(
            StudentExternalIdentity.student_id == student_id,
            StudentExternalIdentity.status == "active",
        )
    )
    link_request = integration_session.scalar(
        select(StudentIdentityLinkRequest).where(
            StudentIdentityLinkRequest.student_id == student_id
        )
    )
    private_inbox = integration_session.get(
        MessagingInboundUpdate, private_claim.update_id
    )
    assert linked_identity is not None
    assert linked_identity.provider_user_id == str(adult_telegram_user_id)
    assert link_request is not None and link_request.status == "consumed"
    assert private_inbox is not None
    assert private_inbox.status == "processed"
    assert private_inbox.normalized_payload is None
    assert linked_identity.verified_at == private_inbox.received_at
    deferred_inbox = integration_session.scalar(
        select(MessagingInboundUpdate).where(
            MessagingInboundUpdate.provider_update_id == "720000010"
        )
    )
    assert deferred_inbox is not None
    assert deferred_inbox.status == "pending"
    assert deferred_inbox.normalized_payload is not None
    deferred_inbox.available_at = integration_session.scalar(
        select(func.clock_timestamp())
    )
    integration_session.flush()
    first_result = process_poll_answer_claim(
        sessions, settings, next_claim("poll_answer")
    )
    assert first_result.disposition == "accepted" and first_result.is_correct is True

    changed_update = {
        "update_id": 720_000_020,
        "poll_answer": {
            "poll_id": transport.poll_id,
            "user": {"id": adult_telegram_user_id, "is_bot": False},
            "option_ids": [1],
            "option_persistent_ids": ["dc69-option-second"],
        },
    }
    assert receive(changed_update).accepted
    changed_result = process_poll_answer_claim(
        sessions, settings, next_claim("poll_answer")
    )
    assert (
        changed_result.disposition == "accepted" and changed_result.is_correct is False
    )

    withdrawal_update = {
        "update_id": 720_000_030,
        "poll_answer": {
            "poll_id": transport.poll_id,
            "user": {"id": adult_telegram_user_id, "is_bot": False},
            "option_ids": [],
            "option_persistent_ids": [],
        },
    }
    assert receive(withdrawal_update).accepted
    withdrawal_result = process_poll_answer_claim(
        sessions, settings, next_claim("poll_answer")
    )
    assert withdrawal_result.disposition == "accepted"
    assert withdrawal_result.is_correct is None

    integration_session.expire_all()
    current_response = integration_session.scalar(
        select(ChallengeResponse).where(ChallengeResponse.challenge_id == challenge.id)
    )
    history = integration_session.scalars(
        select(ChallengeResponseHistory)
        .where(ChallengeResponseHistory.challenge_id == challenge.id)
        .order_by(ChallengeResponseHistory.provider_sequence)
    ).all()
    assert current_response is not None
    assert current_response.status == "retracted"
    assert current_response.selected_question_option_id is None
    assert current_response.selected_option_index is None
    assert [row.action for row in history] == ["answered", "answered", "retracted"]
    assert [row.selected_question_option_id for row in history] == [
        first_option,
        second_option,
        None,
    ]
    assert all(
        row.status == "processed" and row.normalized_payload is None
        for row in integration_session.scalars(
            select(MessagingInboundUpdate).where(
                MessagingInboundUpdate.provider_update_id.in_(
                    ("720000010", "720000020", "720000030")
                )
            )
        )
    )

    before_stale = (
        current_response.last_inbound_update_id,
        current_response.last_sequence_epoch,
        current_response.last_provider_sequence,
        current_response.received_at,
        current_response.updated_at,
    )
    history_count = len(history)
    stale_update = {
        "update_id": 720_000_025,
        "poll_answer": {
            "poll_id": transport.poll_id,
            "user": {"id": adult_telegram_user_id, "is_bot": False},
            "option_ids": [0],
            "option_persistent_ids": ["dc69-option-first"],
        },
    }
    assert receive(stale_update).accepted
    stale_result = process_poll_answer_claim(
        sessions, settings, next_claim("poll_answer")
    )
    integration_session.expire(current_response)
    assert stale_result.disposition == "stale"
    assert (
        current_response.last_inbound_update_id,
        current_response.last_sequence_epoch,
        current_response.last_provider_sequence,
        current_response.received_at,
        current_response.updated_at,
    ) == before_stale
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponseHistory)
            .where(ChallengeResponseHistory.challenge_id == challenge.id)
        )
        == history_count
    )

    fresh_transport = _InboundFlowTelegramTransport()
    fresh_sessions = challenge_scoped_sessionmaker(
        bind=connection,
        challenge_id=challenge.id,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    fresh_provider = TelegramMessagingProvider(
        settings,
        fresh_sessions,
        TelegramBotClient(settings, fresh_transport),
    )
    assert dispatch_telegram_outbox_events(fresh_sessions, fresh_provider) == 0
    assert fresh_transport.methods == []


def test_dc69_terminal_duplicate_replay_uses_separate_guarded_process(
    migrated_integration_engine: Engine, integration_lock
) -> None:
    """A child process cannot replay a terminal receipt into changed response state."""
    bot_id = 9_100_000_000 + uuid4().int % 900_000_000
    account_id = str(bot_id)
    settings = Settings(_env_file=None, telegram_webhook_bot_id=bot_id)
    profile_id = uuid4()
    with Session(migrated_integration_engine, expire_on_commit=False) as session:
        session.execute(
            text("""
                INSERT INTO auth.users
                    (id, aud, role, email, raw_app_meta_data, raw_user_meta_data,
                     created_at, updated_at, is_anonymous)
                VALUES
                    (:id, 'authenticated', 'authenticated', :email,
                     CAST('{}' AS jsonb), CAST('{}' AS jsonb), now(), now(), false)
            """),
            {"id": profile_id, "email": f"dc69-{profile_id}@example.test"},
        )
        session.execute(
            text(
                "INSERT INTO user_profiles(id,display_name) "
                "VALUES (:id,'DC69 synthetic admin')"
            ),
            {"id": profile_id},
        )
        challenge, identity, inbox, first_option, _ = _make_scenario(
            session,
            profile_id,
            bot_id=bot_id,
            account_id=account_id,
        )
        assert identity is not None
        challenge_id = challenge.id
        inbox_id = inbox.id
        inbox_claim_token = inbox.claim_token
        update_id = inbox.provider_update_id
        update_payload = inbox.normalized_payload
        payload_json = json.dumps(update_payload)
        session.commit()

    sessions = sessionmaker(
        bind=migrated_integration_engine, class_=Session, expire_on_commit=False
    )
    with sessions() as session:
        assert inbox_claim_token is not None
        claim = InboundClaim(inbox_id, inbox_claim_token)
        result = process_poll_answer_claim(sessions, settings, claim)
        assert result.disposition == "accepted" and result.is_correct is True

    def read_snapshot() -> tuple[object, ...]:
        with Session(migrated_integration_engine) as session:
            response = session.scalar(
                select(ChallengeResponse).where(
                    ChallengeResponse.challenge_id == challenge_id
                )
            )
            assert response is not None
            correctness = session.scalar(
                select(QuestionOption.is_correct).where(
                    QuestionOption.id == response.selected_question_option_id
                )
            )
            history_rows = session.scalars(
                select(ChallengeResponseHistory)
                .where(ChallengeResponseHistory.challenge_id == challenge_id)
                .order_by(ChallengeResponseHistory.recorded_at)
            ).all()
            terminal_inbox = session.get(MessagingInboundUpdate, inbox_id)
            assert terminal_inbox is not None
            return (
                (
                    response.id,
                    response.status,
                    response.selected_question_option_id,
                    response.selected_option_index,
                    response.last_inbound_update_id,
                    response.last_sequence_epoch,
                    response.last_provider_sequence,
                    response.received_at,
                    response.created_at,
                    response.updated_at,
                    correctness,
                ),
                tuple(
                    (
                        row.id,
                        row.action,
                        row.selected_question_option_id,
                        row.selected_option_index,
                        row.inbound_update_id,
                        row.sequence_epoch,
                        row.provider_sequence,
                        row.received_at,
                        row.recorded_at,
                        (
                            session.scalar(
                                select(QuestionOption.is_correct).where(
                                    QuestionOption.id == row.selected_question_option_id
                                )
                            )
                            if row.selected_question_option_id is not None
                            else None
                        ),
                    )
                    for row in history_rows
                ),
                (
                    terminal_inbox.status,
                    terminal_inbox.normalized_payload,
                    terminal_inbox.attempt_count,
                    terminal_inbox.available_at,
                    terminal_inbox.claim_token,
                    terminal_inbox.claimed_at,
                    terminal_inbox.lease_expires_at,
                    terminal_inbox.processed_at,
                    terminal_inbox.last_error_code,
                    terminal_inbox.received_at,
                    terminal_inbox.created_at,
                    terminal_inbox.updated_at,
                ),
            )

    before = read_snapshot()
    assert before[0][2] == first_option
    assert before[0][-1] is True
    assert before[2][0] == "processed" and before[2][1] is None

    parent_backend_pid = integration_lock.execute(
        text("SELECT pg_backend_pid()")
    ).scalar_one()
    integration_lock.rollback()

    child_code = f"""
import json
import sys
from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker
from app.core.config import Settings
from app.modules.messaging.inbound_repository import persist_inbound_update
from app.modules.messaging.telegram_webhook import NormalizedInboundUpdate
from sqlalchemy import text
from tests.integration_support.database import (
    create_integration_engine, load_integration_target, verify_integration_database,
)

target = load_integration_target(__import__('os').environ)
engine = create_integration_engine(target)

def check_parent_lock_before_write(
    _connection, cursor, statement, _parameters, _context, _executemany
):
    words = statement.lstrip().split(maxsplit=1)
    first_word = words[0].upper() if words else ''
    if first_word in {{
        'INSERT', 'UPDATE', 'DELETE', 'MERGE', 'CREATE', 'ALTER', 'DROP',
        'TRUNCATE', 'GRANT', 'REVOKE',
    }}:
        cursor.execute('''SELECT EXISTS (
            SELECT 1 FROM pg_locks
            WHERE locktype = 'advisory' AND granted
              AND pid = %s
              AND classid = 0 AND objid = 420042 AND objsubid = 1
        )''', ({parent_backend_pid},))
        held = cursor.fetchone()
        if held is None or not held[0]:
            raise RuntimeError('parent integration lock is not held')

event.listen(engine, 'before_cursor_execute', check_parent_lock_before_write)
with engine.connect() as connection:
    verify_integration_database(connection, target)
    parent_lock_held = connection.execute(
        text('''SELECT EXISTS (
            SELECT 1 FROM pg_locks
            WHERE locktype = 'advisory' AND granted
              AND pid = :parent_pid
              AND classid = 0 AND objid = 420042 AND objsubid = 1
        )'''),
        {{'parent_pid': {parent_backend_pid}}},
    ).scalar_one()
    connection.rollback()
if not parent_lock_held:
    raise SystemExit('parent integration lock is not held')
bot_id = {bot_id}
settings = Settings(_env_file=None, telegram_webhook_bot_id=bot_id)
factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
duplicate = NormalizedInboundUpdate(
    provider_update_id={update_id!r}, provider_sequence=77,
    event_kind='poll_answer',
    normalized_payload=json.loads({payload_json!r}),
    rate_limit_subject_digest=b'',
)
with factory() as session:
    receipt = persist_inbound_update(session, settings, duplicate)
    session.commit()
if not receipt.duplicate:
    raise SystemExit(3)
import app.modules.messaging.inbound_dispatch as dispatch
dispatch.get_settings = lambda: settings
dispatch.get_session_factory = lambda _settings: factory
raise SystemExit(dispatch.main([]))
"""
    child = subprocess.run(
        [sys.executable, "-c", child_code],
        cwd=os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert child.returncode == 0, "guarded child process replay failed"
    assert child.stdout.strip() == (
        "Processed 0 private identity update(s); persisted 0 poll response(s), "
        "ignored 0 stale update(s); finalized 0 participant response(s)."
    )
    assert read_snapshot() == before


def _add_poll_answer(
    session: Session,
    source: MessagingInboundUpdate,
    *,
    payload_template: dict[str, object],
    sequence: int,
    option_ids: list[int],
    persistent_ids: list[str],
    receipt_at: datetime | None = None,
) -> MessagingInboundUpdate:
    now = session.scalar(select(func.clock_timestamp()))
    received_at = receipt_at or now
    payload = dict(payload_template)
    payload["option_ids"] = option_ids
    payload["option_persistent_ids"] = persistent_ids
    inbox = MessagingInboundUpdate(
        provider=source.provider,
        provider_account_id=source.provider_account_id,
        provider_update_id=f"dc68-{uuid4()}",
        provider_sequence=sequence,
        sequence_epoch=source.sequence_epoch,
        event_kind="poll_answer",
        normalized_payload=payload,
        status="processing",
        attempt_count=1,
        received_at=received_at,
        available_at=received_at,
        claimed_at=now,
        lease_expires_at=now + timedelta(minutes=5),
        claim_token=uuid4(),
    )
    session.add(inbox)
    session.flush()
    return inbox


def _record_participation_answer(
    session: Session,
    challenge: Challenge,
    source: MessagingInboundUpdate,
    student_id: UUID,
    *,
    sequence: int,
    received_at: datetime,
    option_index: int = 0,
    withdraw: bool = False,
) -> None:
    association = session.scalar(
        select(ProviderPollAssociation)
        .join(
            MessageOutbox,
            MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
        )
        .where(
            ProviderPollAssociation.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_published",
            MessageOutbox.delivery_status == "sent",
        )
    )
    assert association is not None
    identity = StudentExternalIdentity(
        student_id=student_id,
        provider="telegram",
        provider_account_id=source.provider_account_id,
        provider_user_id=str(7_100_000_000 + uuid4().int % 800_000_000),
        status="active",
        verified_at=challenge.published_at - timedelta(minutes=1),
    )
    session.add(identity)
    session.flush()
    option_indexes = [] if withdraw else [option_index]
    persistent_ids = (
        [] if withdraw else ["stable-first" if option_index == 0 else "stable-second"]
    )
    inbox = MessagingInboundUpdate(
        provider="telegram",
        provider_account_id=source.provider_account_id,
        provider_update_id=f"dc79-answer-{uuid4()}",
        provider_sequence=sequence,
        sequence_epoch=source.sequence_epoch,
        event_kind="poll_answer",
        normalized_payload={
            "poll_id": association.provider_poll_id,
            "provider_user_id": identity.provider_user_id,
            "option_ids": option_indexes,
            "option_persistent_ids": persistent_ids,
        },
        status="processing",
        attempt_count=1,
        received_at=received_at,
        available_at=received_at,
        claimed_at=received_at,
        lease_expires_at=received_at + timedelta(minutes=5),
        claim_token=uuid4(),
    )
    session.add(inbox)
    session.flush()
    result = process_poll_answer_in_session(
        session,
        Settings(
            _env_file=None,
            telegram_webhook_bot_id=int(source.provider_account_id),
        ),
        InboundClaim(inbox.id, inbox.claim_token),
    )
    assert result.disposition == "accepted"
    session.flush()


def test_participation_policy_persists_stale_validated_receipt_history(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _identity, first_inbox, first_option, second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
    )
    payload_template = dict(first_inbox.normalized_payload)
    accepted = _process(integration_session, first_inbox)
    assert accepted.disposition == "accepted"
    integration_session.flush()

    stale_inbox = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=76,
        option_ids=[1],
        persistent_ids=["stable-second"],
    )
    stale_result = _process(integration_session, stale_inbox)
    assert stale_result.disposition == "stale"
    assert stale_inbox.status == "processed"
    assert stale_inbox.last_error_code == "poll_response_stale"
    assert stale_inbox.normalized_payload is None
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponseHistory)
            .where(ChallengeResponseHistory.challenge_id == challenge.id)
        )
        == 2
    )
    response = integration_session.scalar(
        select(ChallengeResponse).where(ChallengeResponse.challenge_id == challenge.id)
    )
    assert response is not None
    assert response.selected_question_option_id == first_option
    assert response.selected_question_option_id != second_option


def test_dc78_quarantined_stale_receipt_is_replayed_into_history(
    integration_session: Session, profile_identity: UUID
) -> None:
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, _identity, first_inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
    )
    assert _process(integration_session, first_inbox).disposition == "accepted"
    first_history = integration_session.scalar(
        select(ChallengeResponseHistory).where(
            ChallengeResponseHistory.challenge_id == challenge.id
        )
    )
    assert first_history is not None
    payload_template = {
        "poll_id": integration_session.scalar(
            select(ProviderPollAssociation.provider_poll_id).where(
                ProviderPollAssociation.id == first_history.provider_poll_association_id
            )
        ),
        "provider_user_id": integration_session.scalar(
            select(StudentExternalIdentity.provider_user_id).where(
                StudentExternalIdentity.id == first_history.external_identity_id
            )
        ),
        "option_ids": [1],
        "option_persistent_ids": ["stable-second"],
    }
    stale = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=76,
        option_ids=[1],
        persistent_ids=["stable-second"],
    )
    processed_at = integration_session.scalar(select(func.clock_timestamp()))
    stale.provider_poll_association_id = first_history.provider_poll_association_id
    stale.status = "quarantined"
    stale.claimed_at = None
    stale.lease_expires_at = None
    stale.claim_token = None
    stale.processed_at = processed_at
    stale.last_error_code = "poll_response_stale_evidence_preserved"
    integration_session.flush()

    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    claims = claim_due_inbound_updates(
        sessions,
        provider_account_id=str(bot_id),
        limit=10,
        lease_seconds=60,
        event_kind="poll_answer",
    )
    assert len(claims) == 1
    result = process_poll_answer_claim(
        sessions,
        Settings(_env_file=None, telegram_webhook_bot_id=bot_id),
        claims[0],
    )
    assert result.disposition == "stale"
    integration_session.expire(stale)
    assert stale.status == "processed"
    assert stale.normalized_payload is None
    assert stale.last_error_code == "poll_response_stale"
    history = integration_session.scalar(
        select(ChallengeResponseHistory).where(
            ChallengeResponseHistory.inbound_update_id == stale.id
        )
    )
    assert history is not None
    assert history.acceptance_disposition == "stale_sequence"


def test_finalization_uses_earliest_receipt_and_frozen_sequence_for_settlement(
    integration_session: Session, profile_identity: UUID
) -> None:
    from app.modules.scoring.models import PointTransaction
    from app.modules.scoring.services import settle_challenge
    from tests.integration.test_challenge_scoring_service_postgres import _teacher

    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=20)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, identity, first_inbox, first_option, second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=2),
        identity_verified_at=publication_at - timedelta(minutes=1),
    )
    assert identity is not None
    payload_template = dict(first_inbox.normalized_payload)
    accepted = _process(integration_session, first_inbox)
    assert accepted.disposition == "accepted"

    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    revised = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=78,
        option_ids=[1],
        persistent_ids=["stable-second"],
        receipt_at=challenge.published_at + timedelta(minutes=3),
    )
    revised.status = "pending"
    revised.claimed_at = None
    revised.lease_expires_at = None
    revised.claim_token = None
    revised.processed_at = None
    integration_session.flush()
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=first_inbox.provider_account_id
        )
        == 0
    )
    claims = claim_due_inbound_updates(
        sessions,
        provider_account_id=first_inbox.provider_account_id,
        limit=10,
        lease_seconds=60,
        event_kind="poll_answer",
    )
    assert len(claims) == 1
    assert (
        process_poll_answer_claim(
            sessions,
            Settings(
                _env_file=None,
                telegram_webhook_bot_id=int(first_inbox.provider_account_id),
            ),
            claims[0],
        ).disposition
        == "accepted"
    )

    stale = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=76,
        option_ids=[1],
        persistent_ids=["stable-second"],
        receipt_at=challenge.published_at + timedelta(minutes=1),
    )
    stale_result = _process(integration_session, stale)
    assert stale_result.disposition == "stale"

    exact_deadline = challenge.published_at + timedelta(minutes=6)
    withdrawal = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=79,
        option_ids=[],
        persistent_ids=[],
        receipt_at=exact_deadline,
    )
    assert _process(integration_session, withdrawal).disposition == "accepted"

    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=first_inbox.provider_account_id
        )
        == 1
    )
    finalization = integration_session.scalar(
        select(ChallengeResponseFinalization).where(
            ChallengeResponseFinalization.challenge_id == challenge.id
        )
    )
    assert finalization is not None
    assert finalization.first_valid_received_at == challenge.published_at + timedelta(
        minutes=1
    )
    assert finalization.revision_deadline_at == exact_deadline
    terminal_history = integration_session.get(
        ChallengeResponseHistory, finalization.final_response_history_id
    )
    assert terminal_history is not None
    assert terminal_history.provider_sequence == 78
    assert terminal_history.selected_question_option_id == second_option
    assert terminal_history.selected_question_option_id != first_option
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=first_inbox.provider_account_id
        )
        == 0
    )

    late = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=80,
        option_ids=[0],
        persistent_ids=["stable-first"],
        receipt_at=exact_deadline + timedelta(seconds=1),
    )
    assert _process(integration_session, late).disposition == "accepted"
    current_response = integration_session.scalar(
        select(ChallengeResponse).where(ChallengeResponse.challenge_id == challenge.id)
    )
    assert current_response is not None
    assert current_response.selected_question_option_id == first_option

    integration_session.execute(
        text("SET CONSTRAINTS trg_challenge_participants_sealed IMMEDIATE")
    )
    integration_session.expire_all()
    challenge = integration_session.get(Challenge, challenge.id)
    assert challenge is not None
    if challenge.status != "closed":
        challenge.status = "closed"
        challenge.closed_at = challenge.published_at + timedelta(minutes=30)
        integration_session.flush()
    settlement = settle_challenge(
        integration_session, _teacher(profile_identity), challenge.id
    ).settlement
    transaction = integration_session.scalar(
        select(PointTransaction).where(PointTransaction.settlement_id == settlement.id)
    )
    assert transaction is not None
    assert transaction.outcome == "incorrect"
    assert transaction.points == 0
    assert (
        transaction.final_response_history_id == finalization.final_response_history_id
    )


def test_finalization_caps_revision_at_challenge_cutoff_and_records_unanswered(
    integration_session: Session, profile_identity: UUID
) -> None:
    from app.modules.scoring.models import PointTransaction
    from app.modules.scoring.services import settle_challenge
    from tests.integration.test_challenge_scoring_service_postgres import _teacher

    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=15)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, _identity, inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        extra_participants=1,
        poll_duration_minutes=10,
        answer_revision_minutes=60,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=1),
        identity_verified_at=publication_at - timedelta(minutes=1),
    )
    payload_template = dict(inbox.normalized_payload)
    assert _process(integration_session, inbox).disposition == "accepted"

    at_cutoff = _add_poll_answer(
        integration_session,
        inbox,
        payload_template=payload_template,
        sequence=78,
        option_ids=[1],
        persistent_ids=["stable-second"],
        receipt_at=challenge.closes_at,
    )
    assert _process(integration_session, at_cutoff).disposition == "rejected"

    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
        == 2
    )
    finalizations = integration_session.scalars(
        select(ChallengeResponseFinalization).where(
            ChallengeResponseFinalization.challenge_id == challenge.id
        )
    ).all()
    assert len(finalizations) == 2
    answered = next(row for row in finalizations if row.outcome == "answered")
    unanswered = next(row for row in finalizations if row.outcome == "unanswered")
    assert answered.revision_deadline_at == challenge.closes_at
    assert answered.final_response_history_id is not None
    assert unanswered.first_valid_received_at is None
    assert unanswered.revision_deadline_at is None
    assert unanswered.final_response_history_id is None

    integration_session.expire(challenge)
    if challenge.status == "published":
        close_published_challenge_in_session(
            integration_session,
            challenge,
            closed_at=integration_session.scalar(select(func.clock_timestamp())),
        )
        integration_session.flush()
    settled = settle_challenge(
        integration_session, _teacher(profile_identity), challenge.id
    ).settlement
    unanswered_ledger = integration_session.scalar(
        select(PointTransaction).where(
            PointTransaction.settlement_id == settled.id,
            PointTransaction.student_id == unanswered.student_id,
        )
    )
    assert unanswered_ledger is not None
    assert (unanswered_ledger.outcome, unanswered_ledger.points) == ("unanswered", 0)
    _assert_no_private_outbox_events(
        integration_session, challenge.id, (unanswered.student_id,)
    )


@pytest.mark.parametrize(
    ("answered_count", "expected_event_count", "failure_mode"),
    ((2, 0, None), (3, 1, None), (3, 1, "close_during_failure"), (4, 1, None)),
)
def test_dc79_encouragement_uses_frozen_threshold_and_only_finalized_answers(
    integration_session: Session,
    profile_identity: UUID,
    answered_count: int,
    expected_event_count: int,
    failure_mode: str | None,
) -> None:
    from app.modules.messaging.finalization_service import (
        PARTICIPATION_ENCOURAGEMENT_EVENT,
    )

    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=65)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, identity, inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        extra_participants=4,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=1),
        identity_verified_at=publication_at - timedelta(minutes=1),
        participation_threshold_percent=60,
        participation_evaluation_delay_minutes=60,
    )
    assert identity is not None
    initial_mapping = integration_session.scalar(
        select(TelegramGroupMapping).where(
            TelegramGroupMapping.learning_group_id == challenge.learning_group_id
        )
    )
    initial_association = integration_session.scalar(
        select(ProviderPollAssociation).where(
            ProviderPollAssociation.challenge_id == challenge.id
        )
    )
    assert initial_mapping is not None and initial_association is not None
    initial_mapping.telegram_chat_id = int(initial_association.provider_chat_id)
    integration_session.flush()
    assert _process(integration_session, inbox).disposition == "accepted"
    participants = integration_session.scalars(
        select(ChallengeParticipant.student_id)
        .where(ChallengeParticipant.challenge_id == challenge.id)
        .order_by(ChallengeParticipant.student_id)
    ).all()
    first_identity_id = identity.student_id
    assert first_identity_id in participants
    integration_session.flush()
    extra_student_ids = [
        student_id for student_id in participants if student_id != first_identity_id
    ]
    for index, student_id in enumerate(extra_student_ids[: answered_count - 1]):
        _record_participation_answer(
            integration_session,
            challenge,
            inbox,
            student_id,
            sequence=78 + index,
            received_at=publication_at + timedelta(minutes=2 + index),
            option_index=index % 2,
        )

    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
        == answered_count
    )
    events = integration_session.scalars(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == PARTICIPATION_ENCOURAGEMENT_EVENT,
        )
    ).all()
    assert len(events) == expected_event_count
    intent_count = expected_event_count
    if events:
        event_row = events[0]
        assert event_row.delivery_status == "pending"
        assert event_row.attempt_count == 0
        assert event_row.idempotency_key == (
            f"participation-threshold-reached:{challenge.id}"
        )
        assert event_row.payload["text"] == (
            "Great participation in today's challenge! Keep it up."
        )
        assert not {"answers", "explanation", "correct", "student_id"}.intersection(
            event_row.payload
        )
    else:
        key = f"participation-threshold-reached:{challenge.id}"
        integration_session.add(
            MessageOutbox(
                challenge_id=challenge.id,
                event_type=PARTICIPATION_ENCOURAGEMENT_EVENT,
                idempotency_key=key,
                payload={
                    "challenge_id": str(challenge.id),
                    "learning_group_id": str(challenge.learning_group_id),
                    "text": "Great participation in today's challenge! Keep it up.",
                    "idempotency_key": key,
                },
            )
        )
        integration_session.flush()
        intent_count = 1
        event_row = integration_session.scalar(
            select(MessageOutbox).where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == PARTICIPATION_ENCOURAGEMENT_EVENT,
            )
        )
        assert event_row is not None

    def close_challenge_during_send() -> None:
        with sessions.begin() as session:
            locked_challenge = session.scalar(
                select(Challenge).where(Challenge.id == challenge.id).with_for_update()
            )
            assert locked_challenge is not None
            assert close_published_challenge_in_session(
                session,
                locked_challenge,
                closed_at=session.scalar(select(func.clock_timestamp())),
            )

    transport = _InboundFlowTelegramTransport(
        bot_id=bot_id,
        on_send_message=(
            close_challenge_during_send
            if failure_mode == "close_during_failure"
            else None
        ),
        fail_send_message=failure_mode == "close_during_failure",
    )
    telegram_settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_bot_token=f"{bot_id}:abcdefghijklmnopqrstuvwxyzABCDEFGH",
    )
    provider = TelegramMessagingProvider(
        telegram_settings,
        sessions,
        TelegramBotClient(telegram_settings, transport),
    )
    claimed = _claim_and_deliver_group_message(
        sessions,
        provider,
        event_id=event_row.id,
        challenge_id=challenge.id,
        learning_group_id=challenge.learning_group_id,
    )
    if failure_mode == "close_during_failure":
        assert claimed is True
        integration_session.expire(event_row)
        assert event_row.delivery_status == "failed"
        assert event_row.attempt_count == 1
        assert event_row.last_error == "suppressed_after_challenge_close"
        assert event_row.claimed_at is None
        assert transport.methods == ["getMe", "sendMessage"]
    elif expected_event_count:
        assert claimed is True
        integration_session.expire(event_row)
        assert event_row.delivery_status == "sent", (
            event_row.delivery_status,
            event_row.attempt_count,
            event_row.last_error,
            transport.methods,
        )
        assert event_row.attempt_count == 1
        assert event_row.provider_reference.startswith("telegram-message:v1:")
        assert transport.methods == ["getMe", "sendMessage"]
        assert transport.bodies[-1] == {
            "chat_id": int(
                integration_session.scalar(
                    select(ProviderPollAssociation.provider_chat_id).where(
                        ProviderPollAssociation.challenge_id == challenge.id
                    )
                )
            ),
            "text": "Great participation in today's challenge! Keep it up.",
        }
    else:
        assert claimed is False
        integration_session.expire(event_row)
        assert event_row.delivery_status == "pending"
        assert event_row.attempt_count == 0
        assert transport.methods == []
    if failure_mode is None:
        assert (
            finalize_due_response_evidence(
                sessions, provider_account_id=inbox.provider_account_id
            )
            == 0
        )
    else:
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(MessageOutbox)
            .where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == PARTICIPATION_ENCOURAGEMENT_EVENT,
            )
        )
        == intent_count
    )


def test_dc79_unfinalized_answer_does_not_count_but_finalized_threshold_stages(
    integration_session: Session, profile_identity: UUID
) -> None:
    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=10)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, identity, inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        extra_participants=1,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=1),
        identity_verified_at=publication_at - timedelta(minutes=1),
        participation_threshold_percent=50,
        participation_evaluation_delay_minutes=5,
    )
    assert identity is not None
    payload_template = dict(inbox.normalized_payload)
    assert _process(integration_session, inbox).disposition == "accepted"
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id,
            ChallengeParticipant.student_id != identity.student_id,
        )
    )
    assert student_id is not None
    pending_identity = StudentExternalIdentity(
        student_id=student_id,
        provider="telegram",
        provider_account_id=inbox.provider_account_id,
        provider_user_id=str(7_900_000_000 + uuid4().int % 100_000_000),
        status="active",
        verified_at=publication_at - timedelta(minutes=1),
    )
    integration_session.add(pending_identity)
    integration_session.flush()
    pending_payload = dict(payload_template)
    association = integration_session.get(
        ProviderPollAssociation, inbox.provider_poll_association_id
    )
    assert association is not None
    pending_payload["poll_id"] = association.provider_poll_id
    pending_payload["provider_user_id"] = pending_identity.provider_user_id
    pending = MessagingInboundUpdate(
        provider="telegram",
        provider_account_id=inbox.provider_account_id,
        provider_update_id=f"dc79-pending-{uuid4()}",
        provider_sequence=78,
        sequence_epoch=0,
        event_kind="poll_answer",
        normalized_payload=pending_payload,
        status="pending",
        attempt_count=0,
        received_at=publication_at + timedelta(minutes=2),
        available_at=publication_at + timedelta(minutes=2),
    )
    integration_session.add(pending)
    integration_session.flush()

    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
        == 1
    )
    assert (
        integration_session.scalar(
            select(ChallengeResponseFinalization.outcome).where(
                ChallengeResponseFinalization.challenge_id == challenge.id,
                ChallengeResponseFinalization.student_id == student_id,
            )
        )
        is None
    )
    assert (
        integration_session.scalar(
            select(MessageOutbox.id).where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == "participation_threshold_reached",
            )
        )
        is not None
    )


def test_dc79_limit_reached_stages_threshold_with_finalization_atomically(
    integration_session: Session, profile_identity: UUID
) -> None:
    from app.modules.messaging.finalization_service import (
        PARTICIPATION_ENCOURAGEMENT_EVENT,
    )

    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=10)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, identity, inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        extra_participants=2,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=1),
        identity_verified_at=publication_at - timedelta(minutes=1),
        participation_threshold_percent=34,
        participation_evaluation_delay_minutes=5,
    )
    assert identity is not None
    assert challenge.participation_required_count == 2
    assert challenge.early_completion_required_count == 3
    first_two_participants = integration_session.scalars(
        select(ChallengeParticipant.student_id)
        .where(ChallengeParticipant.challenge_id == challenge.id)
        .order_by(ChallengeParticipant.student_id)
        .limit(2)
    ).all()
    assert len(first_two_participants) == 2

    if identity.student_id in first_two_participants:
        assert _process(integration_session, inbox).disposition == "accepted"
    for index, student_id in enumerate(first_two_participants):
        if student_id == identity.student_id:
            continue
        _record_participation_answer(
            integration_session,
            challenge,
            inbox,
            student_id,
            sequence=78 + index,
            received_at=publication_at + timedelta(minutes=2 + index),
        )

    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id, limit=2
        )
        == 2
    )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponseFinalization)
            .where(ChallengeResponseFinalization.challenge_id == challenge.id)
        )
        == 2
    )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(MessageOutbox)
            .where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == PARTICIPATION_ENCOURAGEMENT_EVENT,
            )
        )
        == 1
    )
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id, limit=2
        )
        == 0
    )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(MessageOutbox)
            .where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == PARTICIPATION_ENCOURAGEMENT_EVENT,
            )
        )
        == 1
    )


def test_dc79_withdrawn_finalization_is_not_participation(
    integration_session: Session, profile_identity: UUID
) -> None:
    from app.modules.scoring.models import PointTransaction

    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=10)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, identity, inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        extra_participants=1,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=1),
        identity_verified_at=publication_at - timedelta(minutes=1),
        participation_threshold_percent=50,
        participation_evaluation_delay_minutes=5,
    )
    payload_template = dict(inbox.normalized_payload)
    assert _process(integration_session, inbox).disposition == "accepted"
    withdrawal = _add_poll_answer(
        integration_session,
        inbox,
        payload_template=payload_template,
        sequence=78,
        option_ids=[],
        persistent_ids=[],
        receipt_at=publication_at + timedelta(minutes=2),
    )
    assert _process(integration_session, withdrawal).disposition == "accepted"
    response_history = integration_session.scalars(
        select(ChallengeResponseHistory)
        .where(ChallengeResponseHistory.challenge_id == challenge.id)
        .order_by(ChallengeResponseHistory.provider_sequence)
    ).all()
    assert [history.action for history in response_history] == ["answered", "retracted"]
    assert integration_session.scalar(select(func.clock_timestamp())) >= (
        response_history[0].received_at + timedelta(minutes=5)
    )
    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
        == 1
    )
    assert (
        integration_session.scalar(
            select(ChallengeResponseFinalization.outcome).where(
                ChallengeResponseFinalization.challenge_id == challenge.id
            )
        )
        == "withdrawn"
    )
    assert (
        integration_session.scalar(
            select(MessageOutbox.id).where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == "participation_threshold_reached",
            )
        )
        is None
    )
    close_published_challenge_in_session(
        integration_session,
        challenge,
        closed_at=integration_session.scalar(select(func.clock_timestamp())),
    )
    integration_session.flush()
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
        == 1
    )
    withdrawn_and_absent = integration_session.scalars(
        select(ChallengeResponseFinalization).where(
            ChallengeResponseFinalization.challenge_id == challenge.id
        )
    ).all()
    assert {item.outcome for item in withdrawn_and_absent} == {
        "withdrawn",
        "unanswered",
    }
    from app.modules.scoring.services import settle_challenge
    from tests.integration.test_challenge_scoring_service_postgres import _teacher

    settled = settle_challenge(
        integration_session, _teacher(profile_identity), challenge.id
    ).settlement
    withdrawn_ledger = integration_session.scalar(
        select(PointTransaction).where(
            PointTransaction.settlement_id == settled.id,
            PointTransaction.student_id == identity.student_id,
        )
    )
    assert withdrawn_ledger is not None
    assert (withdrawn_ledger.outcome, withdrawn_ledger.points) == ("retracted", 0)
    _assert_no_private_outbox_events(
        integration_session,
        challenge.id,
        tuple(item.student_id for item in withdrawn_and_absent),
    )


def test_dc79_early_completion_suppresses_encouragement(
    integration_session: Session, profile_identity: UUID
) -> None:
    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=10)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, identity, inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        extra_participants=3,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=1),
        identity_verified_at=publication_at - timedelta(minutes=1),
        participation_threshold_percent=25,
        participation_evaluation_delay_minutes=5,
        early_completion_threshold_percent=50,
    )
    assert identity is not None
    assert challenge.participation_required_count == 1
    assert challenge.early_completion_required_count == 2
    assert _process(integration_session, inbox).disposition == "accepted"
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id,
            ChallengeParticipant.student_id != identity.student_id,
        )
    )
    assert student_id is not None
    _record_participation_answer(
        integration_session,
        challenge,
        inbox,
        student_id,
        sequence=78,
        received_at=publication_at + timedelta(minutes=2),
    )
    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
        == 2
    )
    assert (
        integration_session.scalar(
            select(MessageOutbox.id).where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == "participation_threshold_reached",
            )
        )
        is None
    )


def test_dc79_closure_suppresses_pending_encouragement_without_claiming_it(
    integration_session: Session, profile_identity: UUID
) -> None:
    from app.modules.challenges.services import close_challenge
    from app.modules.messaging.repository import add_event
    from tests.integration.test_challenge_scoring_service_postgres import _teacher

    now = integration_session.scalar(select(func.clock_timestamp()))
    challenge, _identity, _inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        publication_at=now - timedelta(minutes=10),
    )
    event_row = add_event(
        integration_session,
        challenge_id=challenge.id,
        event_type="participation_threshold_reached",
        idempotency_key=f"participation-threshold-reached:{challenge.id}",
        payload={
            "challenge_id": str(challenge.id),
            "learning_group_id": str(challenge.learning_group_id),
            "text": "Great participation in today's challenge! Keep it up.",
            "idempotency_key": f"participation-threshold-reached:{challenge.id}",
        },
    )
    event_row.attempt_count = 3
    integration_session.flush()
    claimed = claim_due_events(integration_session, limit=10)
    assert event_row.id not in {event.id for event in claimed}
    assert event_row.delivery_status == "pending"

    local_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    with local_sessions() as session:
        close_challenge(session, _teacher(profile_identity), challenge.id)
    integration_session.expire_all()
    suppressed = integration_session.get(MessageOutbox, event_row.id)
    assert suppressed is not None
    assert suppressed.delivery_status == "failed"
    assert suppressed.last_error == "suppressed_after_challenge_close"
    assert suppressed.attempt_count == 3
    assert suppressed.claimed_at is None


def test_dc79_encouragement_and_finalization_rollback_together(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.messaging import finalization_service

    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=10)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, _identity, inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        extra_participants=1,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=1),
        identity_verified_at=publication_at - timedelta(minutes=1),
        participation_threshold_percent=50,
        participation_evaluation_delay_minutes=5,
    )
    assert _process(integration_session, inbox).disposition == "accepted"
    integration_session.flush()
    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    def fail_outbox_insert(*_args, **_kwargs):
        raise RuntimeError("synthetic_encouragement_insert_failure")

    monkeypatch.setattr(
        finalization_service.outbox_repository, "add_event", fail_outbox_insert
    )
    with pytest.raises(RuntimeError, match="synthetic_encouragement_insert_failure"):
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
    integration_session.expire_all()
    assert (
        integration_session.scalar(
            select(ChallengeResponseFinalization.id).where(
                ChallengeResponseFinalization.challenge_id == challenge.id
            )
        )
        is None
    )
    assert (
        integration_session.scalar(
            select(MessageOutbox.id).where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == "participation_threshold_reached",
            )
        )
        is None
    )

    monkeypatch.undo()
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
        == 1
    )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(MessageOutbox)
            .where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == "participation_threshold_reached",
            )
        )
        == 1
    )


def test_dc79_concurrent_manual_runs_stage_once(
    integration_session: Session,
    profile_identity: UUID,
    migrated_integration_engine: Engine,
) -> None:
    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=10)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, _identity, inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        extra_participants=1,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=1),
        identity_verified_at=publication_at - timedelta(minutes=1),
        participation_threshold_percent=50,
        participation_evaluation_delay_minutes=5,
    )
    assert _process(integration_session, inbox).disposition == "accepted"
    provider_account_id = inbox.provider_account_id
    integration_session.commit()
    independent_sessions = sessionmaker(
        bind=migrated_integration_engine,
        class_=Session,
        expire_on_commit=False,
    )
    barrier = Barrier(2)

    def run_manual_processing() -> int:
        barrier.wait(timeout=5)
        return finalize_due_response_evidence(
            independent_sessions, provider_account_id=provider_account_id
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(run_manual_processing)
        second = executor.submit(run_manual_processing)
        finalized_counts = sorted((first.result(timeout=15), second.result(timeout=15)))
    assert finalized_counts == [0, 1]
    with independent_sessions() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(MessageOutbox)
                .where(
                    MessageOutbox.challenge_id == challenge.id,
                    MessageOutbox.event_type == "participation_threshold_reached",
                )
            )
            == 1
        )


def test_finalization_uses_dc73_relevance_and_requires_cleared_payload_history(
    integration_session: Session, profile_identity: UUID
) -> None:
    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=20)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, _identity, inbox, _first_option, _second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=1),
        identity_verified_at=publication_at - timedelta(minutes=1),
    )
    payload_template = dict(inbox.normalized_payload)
    assert _process(integration_session, inbox).disposition == "accepted"

    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    missing_history = _add_poll_answer(
        integration_session,
        inbox,
        payload_template=payload_template,
        sequence=78,
        option_ids=[1],
        persistent_ids=["stable-second"],
        receipt_at=publication_at + timedelta(minutes=3),
    )
    missing_history.provider_poll_association_id = inbox.provider_poll_association_id
    integration_session.flush()
    missing_history.normalized_payload = None
    missing_history.status = "processed"
    missing_history.claimed_at = None
    missing_history.lease_expires_at = None
    missing_history.claim_token = None
    missing_history.processed_at = now
    missing_history.last_error_code = "poll_response_accepted"

    unrelated_payload = dict(payload_template)
    unrelated_payload["poll_id"] = "different-original-poll"
    unrelated = _add_poll_answer(
        integration_session,
        inbox,
        payload_template=unrelated_payload,
        sequence=79,
        option_ids=[0],
        persistent_ids=["stable-first"],
        receipt_at=publication_at + timedelta(minutes=4),
    )
    unrelated.status = "pending"
    unrelated.claimed_at = None
    unrelated.lease_expires_at = None
    unrelated.claim_token = None
    unrelated.processed_at = None
    integration_session.flush()

    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
        == 0
    )
    missing_history.status = "rejected"
    missing_history.last_error_code = "poll_event_invalid"
    integration_session.flush()
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
        == 1
    )


def test_settlement_rechecks_complete_immutable_history_before_scoring(
    integration_session: Session, profile_identity: UUID
) -> None:
    from app.modules.scoring.services import settle_challenge
    from tests.integration.test_challenge_scoring_service_postgres import _teacher

    now = integration_session.scalar(select(func.clock_timestamp()))
    publication_at = now - timedelta(minutes=20)
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, identity, inbox, _first_option, second_option = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        extra_participants=1,
        publication_at=publication_at,
        receipt_at=publication_at + timedelta(minutes=1),
        identity_verified_at=publication_at - timedelta(minutes=1),
    )
    assert identity is not None
    payload_template = dict(inbox.normalized_payload)
    assert _process(integration_session, inbox).disposition == "accepted"
    integration_session.flush()
    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=inbox.provider_account_id
        )
        == 1
    )
    finalization = integration_session.scalar(
        select(ChallengeResponseFinalization).where(
            ChallengeResponseFinalization.challenge_id == challenge.id
        )
    )
    response = integration_session.scalar(
        select(ChallengeResponse).where(ChallengeResponse.challenge_id == challenge.id)
    )
    assert finalization is not None and response is not None
    association_id = inbox.provider_poll_association_id
    assert association_id is not None

    late_inbox = MessagingInboundUpdate(
        provider="telegram",
        provider_account_id=inbox.provider_account_id,
        provider_update_id=f"dc83-late-history-{uuid4()}",
        provider_sequence=99,
        sequence_epoch=0,
        event_kind="poll_answer",
        provider_poll_association_id=None,
        normalized_payload=payload_template,
        status="processing",
        attempt_count=1,
        received_at=publication_at + timedelta(minutes=4),
        available_at=publication_at + timedelta(minutes=4),
        claimed_at=now,
        lease_expires_at=now + timedelta(minutes=5),
        claim_token=uuid4(),
    )
    integration_session.add(late_inbox)
    integration_session.flush()
    late_inbox.provider_poll_association_id = association_id
    integration_session.flush()
    late_inbox.status = "processed"
    late_inbox.claimed_at = None
    late_inbox.lease_expires_at = None
    late_inbox.claim_token = None
    late_inbox.processed_at = now
    late_inbox.normalized_payload = None
    late_inbox.last_error_code = "poll_response_stale"
    integration_session.flush()
    integration_session.add(
        ChallengeResponseHistory(
            challenge_response_id=response.id,
            challenge_id=challenge.id,
            student_id=response.student_id,
            inbound_update_id=late_inbox.id,
            external_identity_id=identity.id,
            provider_poll_association_id=association_id,
            action="answered",
            acceptance_disposition="stale_sequence",
            selected_option_index=1,
            selected_question_option_id=second_option,
            sequence_epoch=0,
            provider_sequence=99,
            received_at=late_inbox.received_at,
        )
    )
    integration_session.execute(
        text("SET CONSTRAINTS trg_challenge_participants_sealed IMMEDIATE")
    )
    if challenge.status != "closed":
        challenge.status = "closed"
        challenge.closed_at = publication_at + timedelta(minutes=30)
        integration_session.flush()

    with pytest.raises(HTTPException) as exc_info:
        settle_challenge(integration_session, _teacher(profile_identity), challenge.id)
    assert exc_info.value.status_code == 409


def test_provider_poll_association_is_private_and_uniquely_indexed(
    integration_session: Session,
) -> None:
    protected = integration_session.scalar(
        text(
            "SELECT relrowsecurity FROM pg_class "
            "WHERE oid='public.provider_poll_associations'::regclass"
        )
    )
    grants = integration_session.execute(
        text(
            "SELECT has_table_privilege("
            "'anon','public.provider_poll_associations','SELECT'), "
            "has_table_privilege("
            "'authenticated','public.provider_poll_associations','INSERT')"
        )
    ).one()
    constraints = set(
        integration_session.scalars(
            text(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid='public.provider_poll_associations'::regclass"
            )
        ).all()
    )

    assert protected is True
    assert tuple(grants) == (False, False)
    assert {
        "uq_provider_poll_associations_publication",
        "uq_provider_poll_associations_provider_poll",
    } <= constraints


def test_publication_finalization_and_mapping_change_resolve_original_poll(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, inbox, first_option, second_option = _make_scenario(
        integration_session, profile_identity
    )
    publication = integration_session.scalar(
        select(MessageOutbox).where(MessageOutbox.challenge_id == challenge.id)
    )
    association = integration_session.scalar(
        select(ProviderPollAssociation).where(
            ProviderPollAssociation.publication_outbox_id == publication.id
        )
    )

    resolution = _resolve(integration_session, inbox)

    assert publication.delivery_status == "sent"
    assert publication.provider_reference.startswith("telegram-poll:v1:")
    assert association is not None
    assert association.provider_chat_id != str(
        integration_session.scalar(
            select(TelegramGroupMapping.telegram_chat_id).where(
                TelegramGroupMapping.learning_group_id == challenge.learning_group_id
            )
        )
    )
    assert association.option_id_order == [str(first_option), str(second_option)]
    assert resolution.disposition == "intent_ready"
    assert resolution.intent is not None
    assert resolution.intent.challenge_id == challenge.id
    assert resolution.intent.selected_question_option_id == first_option
    assert inbox.status == "processing"
    assert inbox.normalized_payload is not None
    assert inbox.last_error_code == "response_intent_deferred_to_dc68"


def test_missing_association_is_quarantined_with_receipt_retained(
    integration_session: Session, profile_identity: UUID
) -> None:
    # Legacy synthetic publication claims can remain committed in the guarded DB.
    # Hide those fixtures only inside this rollback-only test transaction so this
    # missing-association case is not mistaken for an in-flight publication.
    integration_session.execute(
        text(
            "UPDATE message_outbox SET delivery_status='pending', claimed_at=NULL "
            "WHERE event_type='challenge_published' "
            "AND delivery_status='processing' "
            "AND idempotency_key LIKE 'challenge-published:%'"
        )
    )
    _, _, inbox, _, _ = _make_scenario(
        integration_session, profile_identity, with_association=False
    )

    resolution = _resolve(integration_session, inbox)

    assert resolution.disposition == "quarantined"
    assert inbox.status == "quarantined"
    assert inbox.normalized_payload is not None
    assert inbox.last_error_code == "poll_association_unresolved"


def test_answer_waits_for_in_flight_publication_then_resolves_after_finalization(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, inbox, first_option, second_option = _make_scenario(
        integration_session, profile_identity, with_association=False
    )
    publication = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_published",
        )
    )
    stored_reference = publication.provider_reference
    publication.delivery_status = "processing"
    publication.claimed_at = publication.sent_at
    publication.sent_at = None
    publication.provider_reference = None
    integration_session.flush()
    original_received_at = inbox.received_at
    original_payload = dict(inbox.normalized_payload)

    deferred = _resolve(integration_session, inbox)

    now = integration_session.scalar(select(func.clock_timestamp()))
    assert deferred.disposition == "deferred"
    assert inbox.status == "pending"
    assert inbox.available_at > now
    assert inbox.received_at == original_received_at
    assert inbox.normalized_payload == original_payload
    assert inbox.last_error_code == "poll_publication_pending"

    _apply_success_in_session(
        integration_session,
        publication,
        PublishPollResult(
            poll_reference=stored_reference,
            provider="telegram",
            provider_account_id=_ACCOUNT_ID,
            provider_poll_id=inbox.normalized_payload["poll_id"],
            provider_chat_id=str(
                integration_session.scalar(
                    select(TelegramGroupMapping.telegram_chat_id).where(
                        TelegramGroupMapping.learning_group_id
                        == challenge.learning_group_id
                    )
                )
            ),
            provider_message_id="71",
            option_id_order=(first_option, second_option),
            provider_option_id_map={
                "stable-first": first_option,
                "stable-second": second_option,
            },
        ),
    )
    integration_session.flush()

    now = integration_session.scalar(select(func.clock_timestamp()))
    inbox.status = "processing"
    inbox.attempt_count += 1
    inbox.available_at = now
    inbox.claimed_at = now
    inbox.lease_expires_at = now + timedelta(minutes=5)
    inbox.processed_at = None
    inbox.claim_token = uuid4()
    integration_session.flush()
    resolved = _resolve(integration_session, inbox)

    assert resolved.disposition == "intent_ready"
    assert resolved.intent is not None
    assert resolved.intent.challenge_id == challenge.id
    assert inbox.received_at == original_received_at
    assert inbox.normalized_payload == original_payload


def test_association_retry_exhaustion_quarantines_receipt_with_payload(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, inbox, _, _ = _make_scenario(
        integration_session, profile_identity, with_association=False
    )
    publication = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_published",
        )
    )
    publication.delivery_status = "processing"
    publication.claimed_at = publication.sent_at
    publication.sent_at = None
    publication.provider_reference = None
    inbox.attempt_count = 5
    integration_session.flush()
    original_received_at = inbox.received_at
    original_payload = dict(inbox.normalized_payload)

    resolution = _resolve(integration_session, inbox)

    assert resolution.disposition == "quarantined"
    assert inbox.status == "quarantined"
    assert inbox.received_at == original_received_at
    assert inbox.normalized_payload == original_payload
    assert inbox.last_error_code == "poll_association_unresolved"


@pytest.mark.parametrize(
    ("reference_kind", "expected_error"),
    [
        ("malformed", "poll_reference_invalid"),
        ("challenge", "poll_reference_invalid"),
        ("bot", "poll_reference_mismatch"),
        ("poll", "poll_reference_mismatch"),
        ("chat", "poll_reference_mismatch"),
        ("message", "poll_reference_mismatch"),
    ],
)
def test_stored_publication_reference_must_match_poll_association(
    integration_session: Session,
    profile_identity: UUID,
    reference_kind: str,
    expected_error: str,
) -> None:
    challenge, _, inbox, _, _ = _make_scenario(integration_session, profile_identity)
    publication = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_published",
        )
    )
    association = integration_session.scalar(
        select(ProviderPollAssociation).where(
            ProviderPollAssociation.publication_outbox_id == publication.id
        )
    )
    if reference_kind == "malformed":
        publication.provider_reference = "telegram-poll:v1:malformed"
    else:
        reference = _PollReference(
            bot_id=int(association.provider_account_id),
            chat_id=int(association.provider_chat_id),
            challenge_id=challenge.id,
            message_id=int(association.provider_message_id),
            poll_id=association.provider_poll_id,
        )
        if reference_kind == "challenge":
            reference = _PollReference(
                reference.bot_id,
                reference.chat_id,
                uuid4(),
                reference.message_id,
                reference.poll_id,
            )
        elif reference_kind == "bot":
            reference = _PollReference(
                reference.bot_id + 1,
                reference.chat_id,
                reference.challenge_id,
                reference.message_id,
                reference.poll_id,
            )
        elif reference_kind == "poll":
            reference = _PollReference(
                reference.bot_id,
                reference.chat_id,
                reference.challenge_id,
                reference.message_id,
                f"{reference.poll_id}-mismatch",
            )
        elif reference_kind == "chat":
            reference = _PollReference(
                reference.bot_id,
                reference.chat_id + 1,
                reference.challenge_id,
                reference.message_id,
                reference.poll_id,
            )
        elif reference_kind == "message":
            reference = _PollReference(
                reference.bot_id,
                reference.chat_id,
                reference.challenge_id,
                reference.message_id + 1,
                reference.poll_id,
            )
        publication.provider_reference = _encode_reference(reference)

    integration_session.flush()
    resolution = _resolve(integration_session, inbox)

    assert resolution.disposition == "quarantined"
    assert resolution.intent is None
    assert inbox.status == "quarantined"
    assert inbox.normalized_payload is not None
    assert inbox.last_error_code == expected_error


def test_malformed_publication_reference_is_failed_without_retry(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, inbox, first_option, second_option = _make_scenario(
        integration_session, profile_identity, with_association=False
    )
    publication = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_published",
        )
    )
    publication.delivery_status = "processing"
    publication.claimed_at = publication.sent_at
    publication.sent_at = None
    publication.provider_reference = None
    _apply_success_in_session(
        integration_session,
        publication,
        PublishPollResult(
            poll_reference="not-a-telegram-reference",
            provider="telegram",
            provider_account_id=_ACCOUNT_ID,
            provider_poll_id=inbox.normalized_payload["poll_id"],
            provider_chat_id="-10055",
            provider_message_id="71",
            option_id_order=(first_option, second_option),
            provider_option_id_map={
                "stable-first": first_option,
                "stable-second": second_option,
            },
        ),
    )

    assert publication.delivery_status == "failed"
    assert publication.last_error == "unknown_delivery_outcome"
    assert publication.provider_reference == "not-a-telegram-reference"
    assert (
        integration_session.scalar(
            select(ProviderPollAssociation.id).where(
                ProviderPollAssociation.publication_outbox_id == publication.id
            )
        )
        is None
    )


def test_persistent_option_mismatch_is_rejected_and_withdrawal_is_normalized(
    integration_session: Session, profile_identity: UUID
) -> None:
    _, _, mismatch, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        option_ids=[0],
        persistent_ids=["stable-second"],
    )
    mismatch_result = _resolve(integration_session, mismatch)
    assert mismatch_result.disposition == "rejected"
    assert mismatch.status == "rejected"
    assert mismatch.normalized_payload is None

    _, _, withdrawal, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        option_ids=[],
        persistent_ids=[],
    )
    withdrawal_result = _resolve(integration_session, withdrawal)
    assert withdrawal_result.disposition == "intent_ready"
    assert withdrawal_result.intent is not None
    assert withdrawal_result.intent.action == "withdraw"
    assert withdrawal.normalized_payload is not None


def test_identity_revocation_boundary_and_nonparticipant_are_enforced(
    integration_session: Session, profile_identity: UUID
) -> None:
    now = integration_session.scalar(select(func.clock_timestamp()))
    _, _, before_revocation, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        receipt_at=now - timedelta(microseconds=1),
        revoked_at=now,
    )
    valid = _resolve(integration_session, before_revocation)
    assert valid.disposition == "intent_ready"

    _, _, at_revocation, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        receipt_at=now,
        revoked_at=now,
    )
    revoked = _resolve(integration_session, at_revocation)
    assert revoked.disposition == "rejected"
    assert at_revocation.last_error_code == "poll_identity_definitive_rejection"

    _, _, nonparticipant, _, _ = _make_scenario(
        integration_session, profile_identity, participant=False
    )
    ineligible = _resolve(integration_session, nonparticipant)
    assert ineligible.disposition == "rejected"
    assert nonparticipant.last_error_code == "poll_participant_ineligible"


def test_mismatched_bot_account_is_rejected_without_identity_resolution(
    integration_session: Session, profile_identity: UUID
) -> None:
    _, _, inbox, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        account_id=str(_BOT_ID + 1),
    )

    assert inbox.claim_token is not None
    resolution = resolve_poll_answer_in_session(
        integration_session,
        Settings(_env_file=None, telegram_webhook_bot_id=_BOT_ID),
        InboundClaim(inbox.id, inbox.claim_token),
    )

    assert resolution.disposition == "rejected"
    assert inbox.last_error_code == "poll_event_invalid"
    assert inbox.normalized_payload is None


def test_unknown_and_not_yet_verified_identity_are_rejected(
    integration_session: Session, profile_identity: UUID
) -> None:
    _, _, unknown, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        payload_provider_user_id="888888888888888888",
    )
    unknown_result = _resolve(integration_session, unknown)
    assert unknown_result.disposition == "rejected"
    assert unknown.last_error_code == "poll_identity_definitive_rejection"

    receipt_at = integration_session.scalar(select(func.clock_timestamp()))
    _, _, early, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        receipt_at=receipt_at,
        identity_verified_at=receipt_at,
    )
    early_result = _resolve(integration_session, early)
    assert early_result.disposition == "rejected"
    assert early.last_error_code == "poll_identity_definitive_rejection"


def test_deadline_equality_rejects_but_timely_early_close_receipt_is_eligible(
    integration_session: Session, profile_identity: UUID
) -> None:
    _, _, late, _, _ = _make_scenario(
        integration_session, profile_identity, receipt_at_deadline=True
    )
    assert _resolve(integration_session, late).disposition == "rejected"

    now = integration_session.scalar(select(func.clock_timestamp()))
    _, _, timely, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        challenge_status="closed",
        closed_at=now + timedelta(seconds=2),
        receipt_at=now,
    )
    timely_result = _resolve(integration_session, timely)
    assert timely_result.disposition == "intent_ready"


def test_receipt_window_includes_publication_and_excludes_effective_cutoff(
    integration_session: Session, profile_identity: UUID
) -> None:
    anchor = integration_session.scalar(
        select(func.clock_timestamp() + text("interval '1 hour'"))
    )
    before_publication = anchor - timedelta(microseconds=1)
    _, _, early, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        publication_at=anchor,
        receipt_at=before_publication,
    )
    assert _resolve(integration_session, early).disposition == "rejected"
    assert early.last_error_code == "poll_challenge_ineligible"

    _, _, at_publication, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        publication_at=anchor,
        receipt_at=anchor,
    )
    assert _resolve(integration_session, at_publication).disposition == "intent_ready"

    publication_at = anchor - timedelta(hours=1)
    before_cutoff = anchor - timedelta(microseconds=1)
    _, _, timely, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        challenge_status="closed",
        closed_at=anchor,
        publication_at=publication_at,
        receipt_at=before_cutoff,
    )
    assert _resolve(integration_session, timely).disposition == "intent_ready"

    _, _, at_cutoff, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        challenge_status="closed",
        closed_at=anchor,
        publication_at=publication_at,
        receipt_at=anchor,
    )
    assert _resolve(integration_session, at_cutoff).disposition == "rejected"
    assert at_cutoff.last_error_code == "poll_challenge_ineligible"


def test_sequence_ambiguity_marker_keeps_later_poll_unresolved(
    integration_session: Session, profile_identity: UUID
) -> None:
    _, _, inbox, _, _ = _make_scenario(integration_session, profile_identity)
    integration_session.add(
        MessagingInboundUpdate(
            provider="telegram",
            provider_account_id=_ACCOUNT_ID,
            provider_update_id=f"dc67-boundary-{uuid4()}",
            provider_sequence=76,
            sequence_epoch=0,
            event_kind="private_identity_start",
            normalized_payload=None,
            status="rejected",
            attempt_count=1,
            received_at=inbox.received_at - timedelta(minutes=1),
            available_at=inbox.received_at - timedelta(minutes=1),
            processed_at=inbox.received_at,
            last_error_code="sequence_boundary_ambiguous",
        )
    )

    resolution = _resolve(integration_session, inbox)

    assert resolution.disposition == "quarantined"
    assert inbox.status == "quarantined"
    assert inbox.last_error_code == "sequence_boundary_unresolved"
    assert inbox.normalized_payload is not None


def test_first_answer_change_and_withdrawal_are_atomic_with_history(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, first_inbox, first_option, second_option = _make_scenario(
        integration_session, profile_identity
    )
    payload_template = dict(first_inbox.normalized_payload)

    first = _process(integration_session, first_inbox)
    second_inbox = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=78,
        option_ids=[1],
        persistent_ids=["stable-second"],
    )
    second = _process(integration_session, second_inbox)
    withdrawal_inbox = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=79,
        option_ids=[],
        persistent_ids=[],
    )
    withdrawal = _process(integration_session, withdrawal_inbox)

    response = integration_session.scalar(
        select(ChallengeResponse).where(ChallengeResponse.challenge_id == challenge.id)
    )
    history = integration_session.scalars(
        select(ChallengeResponseHistory)
        .where(ChallengeResponseHistory.challenge_id == challenge.id)
        .order_by(ChallengeResponseHistory.provider_sequence)
    ).all()
    answered_count = integration_session.scalar(
        select(func.count())
        .select_from(ChallengeResponse)
        .where(
            ChallengeResponse.challenge_id == challenge.id,
            ChallengeResponse.status == "answered",
        )
    )

    assert first.disposition == "accepted" and first.is_correct is True
    assert second.disposition == "accepted" and second.is_correct is False
    assert withdrawal.disposition == "accepted" and withdrawal.is_correct is None
    assert response is not None
    assert response.status == "retracted"
    assert response.selected_question_option_id is None
    assert response.selected_option_index is None
    assert response.last_inbound_update_id == withdrawal_inbox.id
    assert [item.action for item in history] == ["answered", "answered", "retracted"]
    assert [item.selected_question_option_id for item in history] == [
        first_option,
        second_option,
        None,
    ]
    assert answered_count == 0
    assert all(
        row.status == "processed" and row.normalized_payload is None
        for row in (first_inbox, second_inbox, withdrawal_inbox)
    )


def test_response_tables_are_private_and_database_guards_hold(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, inbox, _, _ = _make_scenario(integration_session, profile_identity)
    assert _process(integration_session, inbox).disposition == "accepted"
    security = integration_session.execute(
        text(
            "SELECT c.relname,c.relrowsecurity,"
            "has_table_privilege('anon',c.oid,'SELECT'),"
            "has_table_privilege('authenticated',c.oid,'INSERT') "
            "FROM pg_class c WHERE c.oid IN "
            "('public.challenge_responses'::regclass,"
            "'public.challenge_response_history'::regclass,"
            "'public.challenge_response_finalizations'::regclass)"
        )
    ).all()
    constraints = set(
        integration_session.scalars(
            text(
                "SELECT conname FROM pg_constraint WHERE conrelid IN "
                "('public.challenge_responses'::regclass,"
                "'public.challenge_response_history'::regclass,"
                "'public.challenge_response_finalizations'::regclass)"
            )
        ).all()
    )
    append_only_trigger = integration_session.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid="
            "'public.challenge_response_history'::regclass "
            "AND tgname='trg_challenge_response_history_append_only' "
            "AND NOT tgisinternal)"
        )
    )
    finalization_append_only_trigger = integration_session.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid="
            "'public.challenge_response_finalizations'::regclass "
            "AND tgname='trg_challenge_response_finalizations_append_only' "
            "AND NOT tgisinternal)"
        )
    )

    assert len(security) == 3
    assert all(row.relrowsecurity and not row[2] and not row[3] for row in security)
    assert {
        "uq_challenge_responses_participant",
        "uq_challenge_responses_last_inbound_update",
        "fk_challenge_responses_participant",
        "uq_challenge_response_history_inbound_update",
        "uq_challenge_response_history_id_participant",
        "fk_challenge_response_history_response_participant",
        "fk_challenge_response_history_participant",
        "uq_challenge_response_finalizations_participant",
        "fk_challenge_response_finalizations_participant",
        "fk_challenge_response_finalizations_history",
    } <= constraints
    applied_sequence_index = integration_session.scalar(
        text(
            "SELECT indexdef FROM pg_indexes WHERE schemaname='public' "
            "AND indexname='uq_challenge_response_history_applied_sequence'"
        )
    )
    assert applied_sequence_index is not None
    assert "WHERE (acceptance_disposition = 'applied_current'::text)" in (
        applied_sequence_index
    )
    assert append_only_trigger is True
    assert finalization_append_only_trigger is True

    with pytest.raises(DBAPIError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "UPDATE challenge_responses SET selected_option_index=NULL "
                    "WHERE challenge_id=:challenge_id"
                ),
                {"challenge_id": challenge.id},
            )
    with pytest.raises(DBAPIError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "UPDATE challenge_response_history SET action='retracted' "
                    "WHERE challenge_id=:challenge_id"
                ),
                {"challenge_id": challenge.id},
            )

    assert (
        integration_session.scalar(
            select(ChallengeResponseHistory.action).where(
                ChallengeResponseHistory.challenge_id == challenge.id
            )
        )
        == "answered"
    )


def test_duplicate_and_stale_sequences_do_not_touch_current_response_or_history(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, first_inbox, _, _ = _make_scenario(
        integration_session, profile_identity
    )
    payload_template = dict(first_inbox.normalized_payload)
    accepted = _process(integration_session, first_inbox)
    newer = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=79,
        option_ids=[1],
        persistent_ids=["stable-second"],
    )
    newer_result = _process(integration_session, newer)
    response = integration_session.scalar(
        select(ChallengeResponse).where(ChallengeResponse.challenge_id == challenge.id)
    )
    assert response is not None
    before = (
        response.last_inbound_update_id,
        response.last_sequence_epoch,
        response.last_provider_sequence,
        response.received_at,
        response.updated_at,
    )
    history_count = integration_session.scalar(
        select(func.count())
        .select_from(ChallengeResponseHistory)
        .where(ChallengeResponseHistory.challenge_id == challenge.id)
    )
    equal = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=79,
        option_ids=[1],
        persistent_ids=["stable-second"],
    )
    lower = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=76,
        option_ids=[1],
        persistent_ids=["stable-second"],
    )
    out_of_order = _add_poll_answer(
        integration_session,
        first_inbox,
        payload_template=payload_template,
        sequence=78,
        option_ids=[0],
        persistent_ids=["stable-first"],
    )

    equal_result = _process(integration_session, equal)
    lower_result = _process(integration_session, lower)
    out_of_order_result = _process(integration_session, out_of_order)
    integration_session.expire(response)

    assert accepted.disposition == "accepted"
    assert newer_result.disposition == "accepted"
    assert equal_result.disposition == "stale"
    assert lower_result.disposition == "stale"
    assert out_of_order_result.disposition == "stale"
    assert (
        response.last_inbound_update_id,
        response.last_sequence_epoch,
        response.last_provider_sequence,
        response.received_at,
        response.updated_at,
    ) == before
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponseHistory)
            .where(ChallengeResponseHistory.challenge_id == challenge.id)
        )
        == history_count
    )
    assert response.last_provider_sequence == 79
    assert response.selected_option_index == 1
    assert equal.status == lower.status == out_of_order.status == "processed"
    assert (
        equal.normalized_payload
        is lower.normalized_payload
        is out_of_order.normalized_payload
        is None
    )


def test_concurrent_newer_response_refreshes_locked_identity_map_state(
    integration_session: Session,
    profile_identity: UUID,
    migrated_integration_engine,
) -> None:
    challenge, _, first_inbox, _, _ = _make_scenario(
        integration_session, profile_identity
    )
    payload_template = dict(first_inbox.normalized_payload)
    assert _process(integration_session, first_inbox).disposition == "accepted"

    response = integration_session.scalar(
        select(ChallengeResponse).where(ChallengeResponse.challenge_id == challenge.id)
    )
    assert response is not None
    assert response.last_provider_sequence == 77
    integration_session.commit()

    # Session A deliberately retains the sequence 77 instance in its identity map.
    with Session(migrated_integration_engine, expire_on_commit=False) as session_a:
        stale_response = session_a.scalar(
            select(ChallengeResponse).where(
                ChallengeResponse.challenge_id == challenge.id
            )
        )
        assert stale_response is not None
        assert stale_response.last_provider_sequence == 77

        with Session(migrated_integration_engine) as session_b:
            newer_inbox = _add_poll_answer(
                session_b,
                first_inbox,
                payload_template=payload_template,
                sequence=79,
                option_ids=[1],
                persistent_ids=["stable-second"],
            )
            assert _process(session_b, newer_inbox).disposition == "accepted"
            session_b.commit()

        with Session(migrated_integration_engine) as verify_session:
            current_response = verify_session.scalar(
                select(ChallengeResponse).where(
                    ChallengeResponse.challenge_id == challenge.id
                )
            )
            assert current_response is not None
            current_before = (
                current_response.last_inbound_update_id,
                current_response.last_sequence_epoch,
                current_response.last_provider_sequence,
                current_response.received_at,
                current_response.updated_at,
            )
            history_count = verify_session.scalar(
                select(func.count())
                .select_from(ChallengeResponseHistory)
                .where(ChallengeResponseHistory.challenge_id == challenge.id)
            )

        stale_inbox = _add_poll_answer(
            session_a,
            first_inbox,
            payload_template=payload_template,
            sequence=78,
            option_ids=[0],
            persistent_ids=["stable-first"],
        )
        result = _process(session_a, stale_inbox)
        session_a.commit()

    assert result.disposition == "stale"
    with Session(migrated_integration_engine) as verify_session:
        current_response = verify_session.scalar(
            select(ChallengeResponse).where(
                ChallengeResponse.challenge_id == challenge.id
            )
        )
        assert current_response is not None
        assert current_response.last_provider_sequence == 79
        assert (
            current_response.last_inbound_update_id,
            current_response.last_sequence_epoch,
            current_response.last_provider_sequence,
            current_response.received_at,
            current_response.updated_at,
        ) == current_before
        assert (
            verify_session.scalar(
                select(func.count())
                .select_from(ChallengeResponseHistory)
                .where(ChallengeResponseHistory.challenge_id == challenge.id)
            )
            == history_count
        )


@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("nonparticipant", "poll_participant_ineligible"),
        ("revoked", "poll_identity_definitive_rejection"),
        ("deadline", "poll_challenge_ineligible"),
    ],
)
def test_invalid_eligibility_or_cutoff_never_persists_response(
    integration_session: Session,
    profile_identity: UUID,
    scenario: str,
    expected_code: str,
) -> None:
    now = integration_session.scalar(select(func.clock_timestamp()))
    kwargs = {
        "participant": scenario != "nonparticipant",
        "revoked_at": now if scenario == "revoked" else None,
        "receipt_at_deadline": scenario == "deadline",
    }
    challenge, _, inbox, _, _ = _make_scenario(
        integration_session, profile_identity, **kwargs
    )

    result = _process(integration_session, inbox)

    assert result.disposition == "rejected"
    assert inbox.last_error_code == expected_code
    assert inbox.status == "rejected"
    assert inbox.normalized_payload is None
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponse)
            .where(ChallengeResponse.challenge_id == challenge.id)
        )
        == 0
    )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponseHistory)
            .where(ChallengeResponseHistory.challenge_id == challenge.id)
        )
        == 0
    )


def test_claim_token_loss_does_not_mutate_response_or_inbox(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, inbox, _, _ = _make_scenario(integration_session, profile_identity)
    old_claim = InboundClaim(inbox.id, inbox.claim_token)
    original_payload = dict(inbox.normalized_payload)
    inbox.claim_token = uuid4()
    integration_session.flush()

    result = process_poll_answer_in_session(integration_session, _settings(), old_claim)

    assert result.disposition == "claim_lost"
    assert inbox.status == "processing"
    assert inbox.normalized_payload == original_payload
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponse)
            .where(ChallengeResponse.challenge_id == challenge.id)
        )
        == 0
    )


def test_history_insert_failure_rolls_back_response_and_inbox_completion(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, inbox, _, _ = _make_scenario(integration_session, profile_identity)
    original_payload = dict(inbox.normalized_payload)

    def reject_history_insert(*_args) -> None:
        raise RuntimeError("synthetic_history_failure")

    event.listen(ChallengeResponseHistory, "before_insert", reject_history_insert)
    try:
        with pytest.raises(RuntimeError, match="synthetic_history_failure"):
            with integration_session.begin_nested():
                _process(integration_session, inbox)
    finally:
        event.remove(ChallengeResponseHistory, "before_insert", reject_history_insert)

    assert inbox.status == "processing"
    assert inbox.normalized_payload == original_payload
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponse)
            .where(ChallengeResponse.challenge_id == challenge.id)
        )
        == 0
    )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(ChallengeResponseHistory)
            .where(ChallengeResponseHistory.challenge_id == challenge.id)
        )
        == 0
    )


def test_concurrent_ingress_ambiguity_marker_is_serialized_before_processing(
    migrated_integration_engine,
) -> None:
    bot_id = 9_200_000_000 + uuid4().int % 800_000_000
    account_id = str(bot_id)
    update_id = uuid4()
    marker_id = uuid4()
    token = uuid4()
    factory = sessionmaker(bind=migrated_integration_engine, class_=Session)
    now = datetime.now().astimezone()
    with factory.begin() as session:
        session.add(
            MessagingInboundUpdate(
                id=update_id,
                provider="telegram",
                provider_account_id=account_id,
                provider_update_id=f"dc68-concurrent-{uuid4()}",
                provider_sequence=10,
                sequence_epoch=0,
                event_kind="poll_answer",
                normalized_payload={},
                status="processing",
                attempt_count=1,
                received_at=now,
                available_at=now,
                claimed_at=now,
                lease_expires_at=now + timedelta(minutes=5),
                claim_token=token,
            )
        )

    marker_ready = Event()
    processor_started = Event()
    processor_finished = Event()
    release_marker = Event()

    def insert_ambiguity_marker() -> None:
        with factory() as session:
            acquire_provider_sequence_lock(
                session,
                provider="telegram",
                provider_account_id=account_id,
            )
            session.add(
                MessagingInboundUpdate(
                    id=marker_id,
                    provider="telegram",
                    provider_account_id=account_id,
                    provider_update_id=f"dc68-boundary-{uuid4()}",
                    provider_sequence=None,
                    sequence_epoch=0,
                    event_kind="private_identity_start",
                    normalized_payload=None,
                    status="rejected",
                    attempt_count=1,
                    received_at=now,
                    available_at=now,
                    processed_at=now,
                    last_error_code="sequence_boundary_ambiguous",
                )
            )
            session.flush()
            marker_ready.set()
            if not release_marker.wait(timeout=5):
                raise TimeoutError("marker lock release was not signaled")
            session.commit()

    def process_answer():
        processor_started.set()
        try:
            return process_poll_answer_claim(
                factory,
                Settings(_env_file=None, telegram_webhook_bot_id=bot_id),
                InboundClaim(update_id, token),
            )
        finally:
            processor_finished.set()

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            marker_task = executor.submit(insert_ambiguity_marker)
            assert marker_ready.wait(timeout=5)
            processor_task = executor.submit(process_answer)
            assert processor_started.wait(timeout=5)
            assert not processor_finished.is_set()
            release_marker.set()
            marker_task.result(timeout=5)
            result = processor_task.result(timeout=5)

        assert result.disposition == "quarantined"
        with factory() as session:
            inbox = session.get(MessagingInboundUpdate, update_id)
            assert inbox is not None
            assert inbox.status == "quarantined"
            assert inbox.normalized_payload == {}
            assert inbox.last_error_code == "sequence_boundary_unresolved"
    finally:
        release_marker.set()
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text(
                    "DELETE FROM messaging_inbound_updates "
                    "WHERE id IN (:update_id, :marker_id)"
                ),
                {"update_id": update_id, "marker_id": marker_id},
            )


@pytest.mark.parametrize("proof_first", (True, False))
def test_concurrent_earlier_proof_and_poll_use_independent_transactions(
    integration_session: Session,
    profile_identity: UUID,
    migrated_integration_engine: Engine,
    proof_first: bool,
) -> None:
    challenge, _, template, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        link_identity=False,
        payload_provider_user_id=str(8_000_000_000 + uuid4().int % 900_000_000),
    )
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    )
    assert student_id is not None
    settings = Settings(
        _env_file=None,
        telegram_webhook_enabled=True,
        telegram_webhook_bot_id=_BOT_ID,
        telegram_webhook_secret_current=SecretStr("B" * 43),
        telegram_bot_username="daily_challenge_test_bot",
        telegram_link_token_pepper=SecretStr("A" * 43),
        telegram_link_token_pepper_version="dc73-v1",
    )
    local_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    with local_sessions() as session:
        issue_telegram_link(
            session,
            settings,
            student_id=student_id,
            admin_profile_id=profile_identity,
        )
        link_request = session.scalar(
            select(StudentIdentityLinkRequest).where(
                StudentIdentityLinkRequest.student_id == student_id
            )
        )
        assert link_request is not None
        proof_received_at = session.scalar(select(func.clock_timestamp()))
        proof = MessagingInboundUpdate(
            provider="telegram",
            provider_account_id=_ACCOUNT_ID,
            provider_update_id=f"dc73-proof-{uuid4()}",
            provider_sequence=78,
            sequence_epoch=0,
            event_kind="private_identity_start",
            normalized_payload={
                "link_token_digest": link_request.credential_digest.hex(),
                "credential_key_version": link_request.credential_key_version,
                "provider_user_id": template.normalized_payload["provider_user_id"],
            },
            status="processing",
            attempt_count=1,
            received_at=proof_received_at,
            available_at=proof_received_at,
            claimed_at=proof_received_at,
            lease_expires_at=proof_received_at + timedelta(minutes=5),
            claim_token=uuid4(),
        )
        session.add(proof)
        original_payload = dict(template.normalized_payload)
        terminal_at = session.scalar(select(func.clock_timestamp()))
        template.status = "rejected"
        template.normalized_payload = None
        template.processed_at = terminal_at
        template.claimed_at = None
        template.lease_expires_at = None
        template.claim_token = None
        template.last_error_code = "poll_identity_definitive_rejection"
        session.flush()
        poll = _add_poll_answer(
            session,
            template,
            payload_template=original_payload,
            sequence=79,
            option_ids=[0],
            persistent_ids=["stable-first"],
        )
        proof_claim = InboundClaim(proof.id, proof.claim_token)
        poll_claim = InboundClaim(poll.id, poll.claim_token)
        initial_poll_receipt = poll.received_at
        session.commit()
    integration_session.commit()

    independent_sessions = sessionmaker(
        bind=migrated_integration_engine,
        class_=Session,
        expire_on_commit=False,
    )
    with independent_sessions() as verify_session:
        persisted_proof = verify_session.get(MessagingInboundUpdate, proof.id)
        assert persisted_proof is not None
        assert persisted_proof.status == "processing"
        assert persisted_proof.claim_token == proof_claim.claim_token
    proof_paused = Event()
    poll_paused = Event()
    opposite_lock_attempted = Event()
    release_pause = Event()
    proof_thread_id: int | None = None
    poll_thread_id: int | None = None

    def run_proof() -> bool:
        nonlocal proof_thread_id
        proof_thread_id = get_ident()
        return process_private_start_claim(independent_sessions, settings, proof_claim)

    def run_poll():
        nonlocal poll_thread_id
        poll_thread_id = get_ident()
        return process_poll_answer_claim(independent_sessions, settings, poll_claim)

    def coordinate_lock_wait(
        _connection, _cursor, statement, parameters, _context, _executemany
    ) -> None:
        nonlocal proof_thread_id, poll_thread_id
        sql = statement.lower()
        thread_id = get_ident()
        holder_is_paused = (
            proof_paused.is_set() if proof_first else poll_paused.is_set()
        )
        if "pg_advisory_xact_lock" in sql and holder_is_paused:
            opposite_lock_attempted.set()
        target_thread_id = proof_thread_id if proof_first else poll_thread_id
        if (
            thread_id == target_thread_id
            and "messaging_inbound_updates" in sql
            and "for update" in sql
        ):
            (proof_paused if proof_first else poll_paused).set()
            if not release_pause.wait(timeout=10):
                raise TimeoutError("proof/poll lock synchronization timed out")

    event.listen(
        migrated_integration_engine, "before_cursor_execute", coordinate_lock_wait
    )
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            if proof_first:
                proof_future = executor.submit(run_proof)
                assert proof_paused.wait(timeout=5)
                poll_future = executor.submit(run_poll)
                assert opposite_lock_attempted.wait(timeout=5)
                release_pause.set()
                assert proof_future.result(timeout=10) is True
                poll_result = poll_future.result(timeout=10)
                assert poll_result.disposition == "accepted"
            else:
                poll_future = executor.submit(run_poll)
                assert poll_paused.wait(timeout=5)
                proof_future = executor.submit(run_proof)
                assert opposite_lock_attempted.wait(timeout=5)
                release_pause.set()
                poll_result = poll_future.result(timeout=10)
                assert poll_result.disposition == "deferred"
                assert proof_future.result(timeout=10) is True
                with independent_sessions.begin() as session:
                    row = session.get(MessagingInboundUpdate, poll.id)
                    assert row is not None and row.status == "pending"
                    now = session.scalar(select(func.clock_timestamp()))
                    row.status = "processing"
                    row.attempt_count += 1
                    row.available_at = now
                    row.claimed_at = now
                    row.lease_expires_at = now + timedelta(minutes=5)
                    row.processed_at = None
                    row.claim_token = uuid4()
                    retry_claim = InboundClaim(row.id, row.claim_token)
                poll_result = process_poll_answer_claim(
                    independent_sessions, settings, retry_claim
                )
                assert poll_result.disposition == "accepted"
    finally:
        release_pause.set()
        event.remove(
            migrated_integration_engine, "before_cursor_execute", coordinate_lock_wait
        )

    with independent_sessions() as session:
        response = session.scalar(
            select(ChallengeResponse).where(
                ChallengeResponse.challenge_id == challenge.id
            )
        )
        assert response is not None
        assert response.received_at == initial_poll_receipt
        proof_row = session.get(MessagingInboundUpdate, proof.id)
        assert proof_row is not None and proof_row.status == "processed"


@pytest.mark.parametrize(
    "proof_status,attempt_count,expected_disposition,expected_error",
    (
        ("pending", 5, "quarantined", "poll_identity_proof_retry_exhausted"),
        ("quarantined", 1, "quarantined", "poll_identity_proof_quarantined"),
    ),
)
def test_earlier_proof_retry_exhaustion_and_quarantine_retain_poll_payload(
    integration_session: Session,
    profile_identity: UUID,
    proof_status: str,
    attempt_count: int,
    expected_disposition: str,
    expected_error: str,
) -> None:
    user_id = str(8_000_000_000 + uuid4().int % 900_000_000)
    challenge, _, poll, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        link_identity=False,
        payload_provider_user_id=user_id,
    )
    original_payload = dict(poll.normalized_payload)
    proof_received_at = poll.received_at - timedelta(seconds=1)
    integration_session.add(
        MessagingInboundUpdate(
            provider=poll.provider,
            provider_account_id=poll.provider_account_id,
            provider_update_id=f"dc73-earlier-proof-{uuid4()}",
            provider_sequence=None,
            sequence_epoch=0,
            event_kind="private_identity_start",
            normalized_payload={"provider_user_id": user_id},
            status=proof_status,
            attempt_count=1,
            received_at=proof_received_at,
            available_at=proof_received_at,
            processed_at=(proof_received_at if proof_status == "quarantined" else None),
            last_error_code=(
                "identity_proof_unresolved" if proof_status == "quarantined" else None
            ),
        )
    )
    poll.attempt_count = attempt_count
    integration_session.flush()

    result = _process(integration_session, poll)

    assert result.disposition == expected_disposition
    assert poll.status == "quarantined"
    assert poll.last_error_code == expected_error
    assert poll.normalized_payload == original_payload
    assert poll.received_at >= challenge.published_at


@pytest.mark.parametrize(
    "explanation,stages_explanation",
    (
        ("A complete immutable explanation.", True),
        (None, False),
        (" \t\r\n ", False),
        ("Invalid\x01explanation", False),
    ),
)
def test_dispatcher_persists_stop_poll_evidence_and_stages_only_valid_explanation(
    integration_session: Session,
    profile_identity: UUID,
    explanation: str | None,
    stages_explanation: bool,
) -> None:
    challenge, _, _, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        explanation=explanation,
        extra_participants=1,
        participation_threshold_percent=100,
        early_completion_threshold_percent=100,
        poll_duration_minutes=30,
        publication_at=datetime.now().astimezone() - timedelta(hours=2),
    )
    participants = integration_session.scalars(
        select(ChallengeParticipant).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    ).all()

    now = integration_session.scalar(select(func.clock_timestamp()))
    assert close_published_challenge_in_session(
        integration_session, challenge, closed_at=now
    )

    for participant in participants:
        integration_session.add(
            ChallengeResponseFinalization(
                challenge_id=challenge.id,
                student_id=participant.student_id,
                outcome="unanswered",
                lifecycle_policy_version="participation-v1",
            )
        )
    integration_session.flush()

    association = integration_session.scalar(
        select(ProviderPollAssociation).where(
            ProviderPollAssociation.challenge_id == challenge.id
        )
    )
    assert association is not None
    sessions = sessionmaker(
        bind=integration_session.connection(),
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    closing = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_closed",
        )
    )
    publication = integration_session.get(
        MessageOutbox, association.publication_outbox_id
    )
    assert closing is not None and publication is not None
    assert publication.provider_reference is not None
    closing.delivery_status = "processing"
    closing.claimed_at = now
    closing.provider_reference = publication.provider_reference
    integration_session.flush()
    _record_success(
        sessions,
        closing.id,
        ClosePollResult(poll_reference=publication.provider_reference),
    )
    integration_session.expire(closing)
    assert closing is not None and closing.delivery_status == "sent"
    evidence = integration_session.scalar(
        select(ProviderPollClosureEvidence).where(
            ProviderPollClosureEvidence.challenge_id == challenge.id
        )
    )
    assert evidence is not None
    assert evidence.provider_poll_association_id == association.id
    final_event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "final_group_explanation",
        )
    )
    assert (final_event is not None) is stages_explanation
    if final_event is not None:
        assert final_event.payload["text"] == "A complete immutable explanation."
        assert final_event.provider_poll_association_id == association.id
        assert final_event.delivery_status == "pending"


def test_expired_poll_closure_stages_only_original_poll_close_intent(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    challenge, _, _, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        explanation="Published explanation.",
        poll_duration_minutes=30,
        publication_at=datetime.now().astimezone() - timedelta(hours=2),
    )

    class ChallengeScopedSession(Session):
        pass

    scoped_challenge_id = challenge.id

    @event.listens_for(ChallengeScopedSession, "do_orm_execute")
    def scope_due_closure(execute_state) -> None:
        if execute_state.is_select:
            execute_state.statement = execute_state.statement.options(
                with_loader_criteria(
                    Challenge,
                    lambda row: row.id == scoped_challenge_id,
                    include_aliases=True,
                )
            )

    savepoint_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=ChallengeScopedSession,
        join_transaction_mode="create_savepoint",
    )

    assert close_due_participation_challenges(savepoint_sessions) == 1
    integration_session.refresh(challenge)
    assert challenge.status == "closed"
    close_event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "challenge_closed",
        )
    )
    assert close_event is not None and close_event.delivery_status == "pending"
    assert (
        integration_session.scalar(
            select(ProviderPollClosureEvidence.id).where(
                ProviderPollClosureEvidence.challenge_id == challenge.id
            )
        )
        is None
    )
    assert (
        integration_session.scalar(
            select(MessageOutbox.id).where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == "final_group_explanation",
            )
        )
        is None
    )


def test_due_closure_candidate_is_not_starved_by_earlier_open_challenge(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    group_id = uuid4()
    integration_session.execute(
        text(
            "INSERT INTO learning_groups(id,name,owner_user_profile_id) "
            "VALUES (:id,:name,:owner)"
        ),
        {
            "id": group_id,
            "name": f"DC-80 batch limit {uuid4()}",
            "owner": profile_identity,
        },
    )
    base_id = 0xDC800000000000000000000000000001
    open_challenge, *_ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        learning_group_id=group_id,
        challenge_id=UUID(int=base_id),
        challenge_date=date.today(),
        publication_at=datetime.now().astimezone(),
        poll_duration_minutes=240,
    )
    due_challenge, *_ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        learning_group_id=group_id,
        challenge_id=UUID(int=base_id + 1),
        challenge_date=date.today() + timedelta(days=1),
        publication_at=datetime.now().astimezone() - timedelta(hours=2),
        poll_duration_minutes=30,
    )
    savepoint_sessions = sessionmaker(
        bind=integration_session.connection(), join_transaction_mode="create_savepoint"
    )

    assert (
        close_due_participation_challenges(
            savepoint_sessions, limit=1, candidate_limit=100
        )
        == 1
    )
    integration_session.refresh(open_challenge)
    integration_session.refresh(due_challenge)
    assert open_challenge.status == "published"
    assert due_challenge.status == "closed"


def _insert_poll_state_claim(
    session: Session,
    association: ProviderPollAssociation,
    *,
    update_id: str | None = None,
) -> InboundClaim:
    now = session.scalar(select(func.clock_timestamp()))
    token = uuid4()
    update = MessagingInboundUpdate(
        provider=association.provider,
        provider_account_id=association.provider_account_id,
        provider_update_id=update_id or f"dc80-poll-state-{uuid4()}",
        event_kind="poll_state",
        normalized_payload={"poll_id": association.provider_poll_id, "is_closed": True},
        status="processing",
        attempt_count=1,
        claimed_at=now,
        lease_expires_at=now + timedelta(minutes=1),
        claim_token=token,
    )
    session.add(update)
    session.flush()
    return InboundClaim(update.id, token)


def _add_all_unanswered_finalizations(session: Session, challenge: Challenge) -> None:
    participants = session.scalars(
        select(ChallengeParticipant).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    ).all()
    for participant in participants:
        session.add(
            ChallengeResponseFinalization(
                challenge_id=challenge.id,
                student_id=participant.student_id,
                outcome="unanswered",
                lifecycle_policy_version="participation-v1",
            )
        )
    session.flush()


def _final_group_explanation_count(session: Session, challenge_id: UUID) -> int:
    return session.scalar(
        select(func.count())
        .select_from(MessageOutbox)
        .where(
            MessageOutbox.challenge_id == challenge_id,
            MessageOutbox.event_type == "final_group_explanation",
        )
    )


@pytest.mark.parametrize(
    ("encouragement_status", "fail_delivery"),
    (("pending", False), ("sent", False), ("sent", True)),
)
def test_database_closure_arrives_last_and_explanation_ignores_other_outcomes(
    integration_session: Session,
    profile_identity: UUID,
    encouragement_status: str,
    fail_delivery: bool,
) -> None:
    from app.modules.challenges.lifecycle_service import (
        close_published_challenge_in_session,
    )

    challenge, _, _, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        explanation="Published explanation.",
        participation_threshold_percent=100,
        extra_participants=1,
        poll_duration_minutes=30,
        publication_at=datetime.now().astimezone() - timedelta(hours=2),
    )
    association = integration_session.scalar(
        select(ProviderPollAssociation).where(
            ProviderPollAssociation.challenge_id == challenge.id
        )
    )
    assert association is not None
    mapping = integration_session.scalar(
        select(TelegramGroupMapping).where(
            TelegramGroupMapping.learning_group_id == challenge.learning_group_id
        )
    )
    assert mapping is not None
    mapping.telegram_chat_id = int(association.provider_chat_id)
    integration_session.flush()
    _add_all_unanswered_finalizations(integration_session, challenge)
    encouragement_key = f"participation-threshold-reached:{challenge.id}"
    integration_session.add(
        MessageOutbox(
            challenge_id=challenge.id,
            event_type="participation_threshold_reached",
            idempotency_key=encouragement_key,
            payload={
                "challenge_id": str(challenge.id),
                "learning_group_id": str(challenge.learning_group_id),
                "text": "A non-revealing encouragement.",
                "idempotency_key": encouragement_key,
            },
            delivery_status=encouragement_status,
            sent_at=(
                datetime.now().astimezone() if encouragement_status == "sent" else None
            ),
        )
    )
    claim = _insert_poll_state_claim(integration_session, association)
    integration_session.flush()

    sessions = sessionmaker(
        bind=integration_session.connection(),
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert process_poll_state_claim(
        sessions, claim, provider_account_id=association.provider_account_id
    )
    assert not process_poll_state_claim(
        sessions, claim, provider_account_id=association.provider_account_id
    )
    assert _final_group_explanation_count(integration_session, challenge.id) == 0

    now = integration_session.scalar(select(func.clock_timestamp()))
    assert close_published_challenge_in_session(
        integration_session, challenge, closed_at=now
    )
    final_event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "final_group_explanation",
        )
    )
    assert final_event is not None
    assert final_event.delivery_status == "pending"
    assert final_event.provider_poll_association_id == association.id
    assert not close_published_challenge_in_session(
        integration_session, challenge, closed_at=now
    )
    assert integration_session.scalar(
        select(MessageOutbox.delivery_status).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "participation_threshold_reached",
        )
    ) == ("failed" if encouragement_status == "pending" else "sent")
    assert (
        integration_session.scalar(
            text(
                "SELECT count(*) FROM challenge_score_settlements "
                "WHERE challenge_id=:challenge_id"
            ),
            {"challenge_id": challenge.id},
        )
        == 0
    )
    assert _final_group_explanation_count(integration_session, challenge.id) == 1

    if fail_delivery:
        final_event.attempt_count = 4
        integration_session.flush()
    transport = _InboundFlowTelegramTransport(fail_send_message=fail_delivery)
    telegram_settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_bot_token=(
            f"{association.provider_account_id}:abcdefghijklmnopqrstuvwxyzABCDEFGH"
        ),
    )
    provider = TelegramMessagingProvider(
        telegram_settings,
        sessions,
        TelegramBotClient(telegram_settings, transport),
    )
    assert final_event is not None
    assert _claim_and_deliver_group_message(
        sessions,
        provider,
        event_id=final_event.id,
        challenge_id=challenge.id,
        learning_group_id=challenge.learning_group_id,
    )
    final_event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "final_group_explanation",
        )
    )
    assert final_event is not None
    integration_session.expire(final_event)
    assert final_event.delivery_status == ("failed" if fail_delivery else "sent"), (
        final_event.delivery_status,
        final_event.attempt_count,
        final_event.last_error,
        transport.methods,
    )
    assert final_event.attempt_count == (5 if fail_delivery else 1)
    assert final_event.last_error == ("rate_limited" if fail_delivery else None)
    if not fail_delivery:
        assert final_event.provider_reference.startswith("telegram-message:v1:")
    assert transport.methods == ["getMe", "sendMessage"]
    assert transport.bodies[-1] == {
        "chat_id": int(association.provider_chat_id),
        "text": "Published explanation.",
    }


def test_complete_finalization_arrives_last_after_database_and_provider_closure(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    from app.modules.messaging.lifecycle_service import (
        stage_final_group_explanation_if_ready,
    )

    challenge, _, _, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        explanation="Published explanation.",
        participation_threshold_percent=100,
        extra_participants=1,
        poll_duration_minutes=30,
        publication_at=datetime.now().astimezone() - timedelta(hours=2),
    )
    association = integration_session.scalar(
        select(ProviderPollAssociation).where(
            ProviderPollAssociation.challenge_id == challenge.id
        )
    )
    assert association is not None
    mapping = integration_session.scalar(
        select(TelegramGroupMapping).where(
            TelegramGroupMapping.learning_group_id == challenge.learning_group_id
        )
    )
    assert mapping is not None
    mapping.telegram_chat_id = int(association.provider_chat_id)
    integration_session.flush()
    now = integration_session.scalar(select(func.clock_timestamp()))
    assert close_published_challenge_in_session(
        integration_session, challenge, closed_at=now
    )
    claim = _insert_poll_state_claim(integration_session, association)
    sessions = sessionmaker(
        bind=integration_session.connection(),
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert process_poll_state_claim(
        sessions, claim, provider_account_id=association.provider_account_id
    )
    assert _final_group_explanation_count(integration_session, challenge.id) == 0

    _add_all_unanswered_finalizations(integration_session, challenge)
    assert stage_final_group_explanation_if_ready(integration_session, challenge)
    assert not stage_final_group_explanation_if_ready(integration_session, challenge)
    assert _final_group_explanation_count(integration_session, challenge.id) == 1

    transport = _InboundFlowTelegramTransport()
    telegram_settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_bot_token=(
            f"{association.provider_account_id}:abcdefghijklmnopqrstuvwxyzABCDEFGH"
        ),
    )
    provider = TelegramMessagingProvider(
        telegram_settings,
        sessions,
        TelegramBotClient(telegram_settings, transport),
    )
    final_event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "final_group_explanation",
        )
    )
    assert final_event is not None
    assert _claim_and_deliver_group_message(
        sessions,
        provider,
        event_id=final_event.id,
        challenge_id=challenge.id,
        learning_group_id=challenge.learning_group_id,
    )
    final_event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "final_group_explanation",
        )
    )
    assert final_event is not None
    integration_session.expire(final_event)
    assert final_event.delivery_status == "sent"
    assert transport.methods == ["getMe", "sendMessage"]
    assert transport.bodies[-1] == {
        "chat_id": int(association.provider_chat_id),
        "text": "Published explanation.",
    }


def test_provider_closure_confirmation_arrives_last_after_database_and_finalization(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    from app.modules.challenges.lifecycle_service import (
        close_published_challenge_in_session,
    )

    challenge, _, _, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        explanation="Published explanation.",
        participation_threshold_percent=100,
        extra_participants=1,
        poll_duration_minutes=30,
        publication_at=datetime.now().astimezone() - timedelta(hours=2),
    )
    association = integration_session.scalar(
        select(ProviderPollAssociation).where(
            ProviderPollAssociation.challenge_id == challenge.id
        )
    )
    assert association is not None
    mapping = integration_session.scalar(
        select(TelegramGroupMapping).where(
            TelegramGroupMapping.learning_group_id == challenge.learning_group_id
        )
    )
    assert mapping is not None
    mapping.telegram_chat_id = int(association.provider_chat_id)
    integration_session.flush()
    _add_all_unanswered_finalizations(integration_session, challenge)
    now = integration_session.scalar(select(func.clock_timestamp()))
    assert close_published_challenge_in_session(
        integration_session, challenge, closed_at=now
    )
    assert _final_group_explanation_count(integration_session, challenge.id) == 0

    claim = _insert_poll_state_claim(integration_session, association)
    sessions = sessionmaker(
        bind=integration_session.connection(),
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert process_poll_state_claim(
        sessions, claim, provider_account_id=association.provider_account_id
    )
    assert _final_group_explanation_count(integration_session, challenge.id) == 1

    final_event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.event_type == "final_group_explanation",
        )
    )
    assert final_event is not None
    transport = _InboundFlowTelegramTransport()
    telegram_settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_bot_token=(
            f"{association.provider_account_id}:abcdefghijklmnopqrstuvwxyzABCDEFGH"
        ),
    )
    provider = TelegramMessagingProvider(
        telegram_settings,
        sessions,
        TelegramBotClient(telegram_settings, transport),
    )
    assert _claim_and_deliver_group_message(
        sessions,
        provider,
        event_id=final_event.id,
        challenge_id=challenge.id,
        learning_group_id=challenge.learning_group_id,
    )
    integration_session.expire(final_event)
    assert final_event.delivery_status == "sent"
    assert transport.methods == ["getMe", "sendMessage"]
    assert transport.bodies[-1] == {
        "chat_id": int(association.provider_chat_id),
        "text": "Published explanation.",
    }


def test_concurrent_poll_closure_processing_stages_one_explanation(
    integration_session: Session,
    profile_identity: UUID,
    migrated_integration_engine: Engine,
) -> None:
    from app.modules.challenges.lifecycle_service import (
        close_published_challenge_in_session,
    )

    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, _, _, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        account_id=str(bot_id),
        bot_id=bot_id,
        explanation="Published explanation.",
        extra_participants=1,
        poll_duration_minutes=30,
        publication_at=datetime.now().astimezone() - timedelta(hours=2),
    )
    association = integration_session.scalar(
        select(ProviderPollAssociation).where(
            ProviderPollAssociation.challenge_id == challenge.id
        )
    )
    assert association is not None
    challenge_id = challenge.id
    provider_account_id = association.provider_account_id
    provider_name = association.provider
    provider_poll_id = association.provider_poll_id
    _add_all_unanswered_finalizations(integration_session, challenge)
    now = integration_session.scalar(select(func.clock_timestamp()))
    assert close_published_challenge_in_session(
        integration_session, challenge, closed_at=now
    )
    for index in range(2):
        integration_session.add(
            MessagingInboundUpdate(
                provider=provider_name,
                provider_account_id=provider_account_id,
                provider_update_id=f"dc80-concurrent-poll-state-{uuid4()}-{index}",
                event_kind="poll_state",
                normalized_payload={
                    "poll_id": provider_poll_id,
                    "is_closed": True,
                },
            )
        )
    integration_session.commit()

    independent_sessions = sessionmaker(
        bind=migrated_integration_engine,
        class_=Session,
        expire_on_commit=False,
    )
    barrier = Barrier(2)

    def reconcile_one_update() -> bool:
        barrier.wait(timeout=5)
        claims = claim_due_inbound_updates(
            independent_sessions,
            provider_account_id=provider_account_id,
            limit=1,
            lease_seconds=60,
            event_kind="poll_state",
        )
        return bool(
            len(claims) == 1
            and process_poll_state_claim(
                independent_sessions,
                claims[0],
                provider_account_id=provider_account_id,
            )
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(reconcile_one_update) for _ in range(2)]
        outcomes = [future.result(timeout=20) for future in futures]
    assert outcomes == [True, True]
    with independent_sessions() as session:
        assert _final_group_explanation_count(session, challenge_id) == 1
        assert (
            session.scalar(
                select(func.count())
                .select_from(ProviderPollClosureEvidence)
                .where(ProviderPollClosureEvidence.challenge_id == challenge_id)
            )
            == 2
        )


def test_private_incorrect_explanation_uses_full_participation_and_original_identity(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    """Full answered participation accelerates only finalized wrong answers."""
    now = integration_session.scalar(select(func.clock_timestamp()))
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, identity, inbox, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        bot_id=bot_id,
        account_id=str(bot_id),
        extra_participants=0,
        option_ids=[1],
        persistent_ids=["stable-second"],
        publication_at=now - timedelta(minutes=20),
        receipt_at=now - timedelta(minutes=10),
        identity_verified_at=now - timedelta(minutes=30),
        answer_revision_minutes=1,
        explanation="Approved private explanation.",
    )
    assert identity is not None
    assert _process(integration_session, inbox).is_correct is False
    integration_session.flush()
    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=identity.provider_account_id
        )
        == 1
    )
    event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == challenge.id,
            MessageOutbox.student_id == identity.student_id,
            MessageOutbox.event_type == "private_incorrect_explanation",
        )
    )
    assert event is not None
    assert event.finalization_id is not None
    assert event.payload["text"] == "Approved private explanation."
    assert (
        finalize_due_response_evidence(
            sessions, provider_account_id=identity.provider_account_id
        )
        == 0
    )
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(MessageOutbox)
            .where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.student_id == identity.student_id,
                MessageOutbox.event_type == "private_incorrect_explanation",
            )
        )
        == 1
    )

    first_claim = _claim_telegram_private_message(
        sessions,
        _PrivateMessageCandidate(event.id, challenge.id, identity.student_id),
    )
    assert first_claim is not None
    _record_failure(
        sessions,
        first_claim.event.id,
        MessagingProviderError(MessagingErrorCode.TEMPORARY_FAILURE),
    )
    integration_session.expire(event)
    assert event.delivery_status == "pending"
    assert event.attempt_count == 1
    assert event.last_error == "temporary_failure"
    integration_session.execute(
        update(MessageOutbox)
        .where(MessageOutbox.id == event.id)
        .values(available_at=func.clock_timestamp())
    )
    integration_session.flush()
    claimed = _claim_telegram_private_message(
        sessions,
        _PrivateMessageCandidate(event.id, challenge.id, identity.student_id),
    )
    assert claimed is not None
    integration_session.expire(event)
    assert event.attempt_count == 2
    assert claimed.dispatch_context.recipient_id == identity.provider_user_id
    assert claimed.dispatch_context.provider_account_id == identity.provider_account_id
    transport = _InboundFlowTelegramTransport(bot_id=bot_id)
    settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_bot_token="123456789:abcdefghijklmnopqrstuvwxyzABCDEFGH",
        telegram_webhook_bot_id=bot_id,
    )
    provider = TelegramMessagingProvider(
        settings,
        sessions,
        TelegramBotClient(settings, transport),
    )
    result = _run_provider(
        provider.send_private_message(
            claimed.request, dispatch_context=claimed.dispatch_context
        )
    )
    _record_success(sessions, claimed.event.id, result)
    assert transport.methods == ["getMe", "sendMessage"]
    assert transport.bodies[-1] == {
        "chat_id": int(identity.provider_user_id),
        "text": "Approved private explanation.",
    }
    integration_session.expire_all()
    sent = integration_session.get(MessageOutbox, event.id)
    assert sent is not None and sent.delivery_status == "sent"

    # A second challenge proves the configured personal delay independently of
    # full participation and exercises the manual dispatcher end to end.
    delay_now = integration_session.scalar(select(func.clock_timestamp()))
    delay_bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    delay_challenge, delay_identity, delay_inbox, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        bot_id=delay_bot_id,
        account_id=str(delay_bot_id),
        extra_participants=1,
        option_ids=[1],
        persistent_ids=["stable-second"],
        publication_at=delay_now - timedelta(hours=2),
        receipt_at=delay_now - timedelta(minutes=61),
        identity_verified_at=delay_now - timedelta(hours=3),
        answer_revision_minutes=1,
        explanation="Approved delayed private explanation.",
    )
    assert delay_identity is not None
    delay_result = _process(integration_session, delay_inbox)
    assert delay_result.disposition == "accepted"
    assert delay_result.is_correct is False
    delay_history = integration_session.scalar(
        select(ChallengeResponseHistory).where(
            ChallengeResponseHistory.challenge_id == delay_challenge.id,
            ChallengeResponseHistory.student_id == delay_identity.student_id,
        )
    )
    assert delay_history is not None
    assert delay_history.received_at >= delay_challenge.published_at
    assert delay_history.received_at + timedelta(minutes=1) <= (
        integration_session.scalar(select(func.clock_timestamp()))
    )
    assert delay_challenge.private_explanation_delay_minutes == 60
    delay_sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    assert (
        finalize_due_response_evidence(
            delay_sessions, provider_account_id=delay_identity.provider_account_id
        )
        == 1
    )
    delay_event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == delay_challenge.id,
            MessageOutbox.student_id == delay_identity.student_id,
            MessageOutbox.event_type == "private_incorrect_explanation",
        )
    )
    assert delay_event is not None
    assert delay_event.finalization_id is not None
    assert delay_event.payload["text"] == "Approved delayed private explanation."
    finalizations = integration_session.scalars(
        select(ChallengeResponseFinalization).where(
            ChallengeResponseFinalization.challenge_id == delay_challenge.id
        )
    ).all()
    assert [item.outcome for item in finalizations] == ["answered"]
    assert finalizations[0].first_valid_received_at + timedelta(
        minutes=60
    ) <= integration_session.scalar(select(func.clock_timestamp()))
    assert delay_challenge.eligible_participant_count == 2
    scoring_before_dispatch = _scoring_evidence_snapshot(
        integration_session, delay_challenge.id
    )
    delay_transport = _InboundFlowTelegramTransport(bot_id=delay_bot_id)
    delay_settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_bot_token="123456789:abcdefghijklmnopqrstuvwxyzABCDEFGH",
        telegram_webhook_bot_id=delay_bot_id,
    )
    delay_dispatch_sessions = challenge_scoped_sessionmaker(
        bind=integration_session.connection(),
        challenge_id=delay_challenge.id,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    delay_provider = TelegramMessagingProvider(
        delay_settings,
        delay_dispatch_sessions,
        TelegramBotClient(delay_settings, delay_transport),
    )
    assert dispatch_telegram_outbox_events(delay_dispatch_sessions, delay_provider) == 1
    assert delay_transport.methods == ["getMe", "sendMessage"]
    assert delay_transport.bodies[-1] == {
        "chat_id": int(delay_identity.provider_user_id),
        "text": "Approved delayed private explanation.",
    }
    integration_session.expire(delay_event)
    assert delay_event.delivery_status == "sent"
    assert (
        finalize_due_response_evidence(
            delay_sessions, provider_account_id=delay_identity.provider_account_id
        )
        == 0
    )
    assert dispatch_telegram_outbox_events(delay_dispatch_sessions, delay_provider) == 0
    assert delay_transport.methods == ["getMe", "sendMessage"]
    scoring_after_dispatch = _scoring_evidence_snapshot(
        integration_session, delay_challenge.id
    )
    assert scoring_after_dispatch == scoring_before_dispatch


def test_private_explanation_does_not_accelerate_at_closure_and_holds_revoked_identity(
    integration_session: Session,
    profile_identity: UUID,
) -> None:
    """Closure with incomplete participation and revoked routes remain held."""
    now = integration_session.scalar(select(func.clock_timestamp()))
    first_bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, identity, inbox, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        bot_id=first_bot_id,
        account_id=str(first_bot_id),
        extra_participants=1,
        option_ids=[1],
        persistent_ids=["stable-second"],
        publication_at=now - timedelta(minutes=20),
        receipt_at=now - timedelta(minutes=10),
        identity_verified_at=now - timedelta(minutes=30),
        answer_revision_minutes=1,
        challenge_status="closed",
        closed_at=now - timedelta(minutes=1),
        explanation="Approved private explanation.",
    )
    assert identity is not None
    assert _process(integration_session, inbox).is_correct is False
    integration_session.flush()
    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    finalize_due_response_evidence(
        sessions, provider_account_id=identity.provider_account_id
    )
    assert (
        integration_session.scalar(
            select(MessageOutbox.id).where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == "private_incorrect_explanation",
            )
        )
        is None
    )

    # A separate fully answered challenge stages, then revocation prevents claim.
    now = integration_session.scalar(select(func.clock_timestamp()))
    second_bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    eligible, linked, answer, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        bot_id=second_bot_id,
        account_id=str(second_bot_id),
        option_ids=[1],
        persistent_ids=["stable-second"],
        publication_at=now - timedelta(minutes=20),
        receipt_at=now - timedelta(minutes=10),
        identity_verified_at=now - timedelta(minutes=30),
        answer_revision_minutes=1,
        explanation="Approved private explanation.",
    )
    assert linked is not None
    assert _process(integration_session, answer).is_correct is False
    integration_session.flush()
    finalize_due_response_evidence(
        sessions, provider_account_id=linked.provider_account_id
    )
    private_event = integration_session.scalar(
        select(MessageOutbox).where(
            MessageOutbox.challenge_id == eligible.id,
            MessageOutbox.event_type == "private_incorrect_explanation",
        )
    )
    assert private_event is not None
    revoked_at = integration_session.scalar(select(func.clock_timestamp()))
    linked.status = "revoked"
    linked.revoked_at = revoked_at
    linked.revoked_by_user_profile_id = profile_identity
    integration_session.flush()
    assert (
        _claim_telegram_private_message(
            sessions,
            _PrivateMessageCandidate(private_event.id, eligible.id, linked.student_id),
        )
        is None
    )
    integration_session.expire(private_event)
    assert private_event.delivery_status == "pending"
    assert private_event.attempt_count == 0


def test_automation_private_explanation_rechecks_large_participant_set_fairly(
    integration_session: Session,
    profile_identity: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Automation bounds reevaluation and resumes across participant pages."""
    now = integration_session.scalar(select(func.clock_timestamp()))
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    challenge, identity, _, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        lifecycle_policy_version="participation-v1",
        bot_id=bot_id,
        account_id=str(bot_id),
        extra_participants=204,
        option_ids=[1],
        persistent_ids=["stable-second"],
        publication_at=now - timedelta(minutes=5),
        identity_verified_at=now - timedelta(minutes=10),
        explanation="Bounded participant explanation.",
    )
    assert identity is not None
    sessions = sessionmaker(
        bind=integration_session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    observed_pages: list[tuple[UUID, ...]] = []
    stage_explanations = finalization_service._stage_due_incorrect_explanations

    def record_page(session, challenge_row, *, student_ids=None):
        assert student_ids is not None
        observed_pages.append(tuple(student_ids))
        return stage_explanations(session, challenge_row, student_ids=student_ids)

    monkeypatch.setattr(
        finalization_service, "_stage_due_incorrect_explanations", record_page
    )

    for _ in range(3):
        finalize_due_response_evidence(
            sessions,
            provider_account_id=identity.provider_account_id,
            max_associations=1,
            max_participant_rows=100,
        )

    assert [len(page) for page in observed_pages] == [100, 100, 100]
    assert set(observed_pages[0]).isdisjoint(observed_pages[1])
    assert len(set().union(*map(set, observed_pages))) == 205
    assert (
        len(set(observed_pages[2]) - set(observed_pages[0]) - set(observed_pages[1]))
        == 5
    )
