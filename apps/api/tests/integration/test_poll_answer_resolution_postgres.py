"""Guarded PostgreSQL coverage for DC-67 poll association and resolution."""

from datetime import date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.messaging.contracts import (
    PollOption,
    PublishPollRequest,
    PublishPollResult,
)
from app.modules.messaging.dispatcher import _apply_success_in_session
from app.modules.messaging.identity_models import StudentExternalIdentity
from app.modules.messaging.inbound_repository import InboundClaim
from app.modules.messaging.models import (
    MessageOutbox,
    MessagingInboundUpdate,
    ProviderPollAssociation,
)
from app.modules.messaging.providers.telegram import _encode_reference, _PollReference
from app.modules.messaging.response_resolution import resolve_poll_answer_in_session
from app.modules.telegram_groups.models import TelegramGroupMapping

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
    account_id: str = _ACCOUNT_ID,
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
) -> tuple[Challenge, StudentExternalIdentity, MessagingInboundUpdate, UUID, UUID]:
    now = session.scalar(select(func.clock_timestamp()))
    poll_id = f"dc67-{uuid4().hex}"
    chat_id = -(10_000_000_000 + uuid4().int % 1_000_000_000)
    grade_id = session.scalar(
        text("SELECT id FROM academic_classes WHERE grade_level=3 LIMIT 1")
    )
    group_id = session.scalar(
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
    challenge = Challenge(
        learning_group_id=group_id,
        question_id=question,
        created_by_user_profile_id=profile_id,
        challenge_date=date.today(),
        time_zone="Asia/Kolkata",
        closes_at=now + timedelta(days=1),
    )
    session.add(challenge)
    session.flush()
    session.add(
        ChallengeParticipant(
            challenge_id=challenge.id,
            student_id=eligible_student_id,
            display_name_snapshot="DC67 eligible student",
            grade_level_snapshot=3,
        )
    )
    session.flush()
    challenge.status = "published"
    challenge.published_at = now - timedelta(minutes=5)
    session.flush()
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
        _PollReference(_BOT_ID, chat_id, challenge.id, 71, poll_id)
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
        provider_account_id=_ACCOUNT_ID,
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

    mapping = TelegramGroupMapping(
        learning_group_id=group_id,
        telegram_chat_id=chat_id,
        registration_status="active",
        registered_by_user_profile_id=profile_id,
    )
    session.add(mapping)
    identity = StudentExternalIdentity(
        student_id=linked_student_id,
        provider="telegram",
        provider_account_id=_ACCOUNT_ID,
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
            "provider_user_id": payload_provider_user_id or identity.provider_user_id,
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
    if with_association:
        mapping.telegram_chat_id = -(20_000_000_000 + uuid4().int % 1_000_000_000)
        session.flush()
    return challenge, identity, inbound, first_option, second_option


def _resolve(session: Session, inbox: MessagingInboundUpdate):
    assert inbox.claim_token is not None
    return resolve_poll_answer_in_session(
        session,
        _settings(),
        InboundClaim(inbox.id, inbox.claim_token),
    )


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
    assert at_revocation.last_error_code == "poll_identity_unresolved"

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

    resolution = _resolve(integration_session, inbox)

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
    assert unknown.last_error_code == "poll_identity_unresolved"

    receipt_at = integration_session.scalar(select(func.clock_timestamp()))
    _, _, early, _, _ = _make_scenario(
        integration_session,
        profile_identity,
        receipt_at=receipt_at,
        identity_verified_at=receipt_at,
    )
    early_result = _resolve(integration_session, early)
    assert early_result.disposition == "rejected"
    assert early.last_error_code == "poll_identity_unresolved"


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
