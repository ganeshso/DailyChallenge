"""Guarded PostgreSQL checks for the DC-57 outbox schema and security."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.modules.messaging.contracts import PollOption, PublishPollRequest
from app.modules.messaging.dispatcher import dispatch_outbox_events
from app.modules.messaging.errors import MessagingErrorCode
from app.modules.messaging.providers.fake import FakeMessagingProvider, FakeOperation

pytestmark = pytest.mark.integration


def test_message_outbox_is_rls_protected_and_has_named_constraints(
    integration_session: Session,
) -> None:
    protected = integration_session.execute(
        text(
            "SELECT relrowsecurity FROM pg_class "
            "WHERE oid='public.message_outbox'::regclass"
        )
    ).scalar_one()
    assert protected is True

    browser_grants = integration_session.execute(
        text(
            "SELECT has_table_privilege('anon','public.message_outbox','SELECT'), "
            "has_table_privilege('anon','public.message_outbox','INSERT'), "
            "has_table_privilege('authenticated','public.message_outbox','SELECT'), "
            "has_table_privilege('authenticated','public.message_outbox','INSERT')"
        )
    ).one()
    assert tuple(browser_grants) == (False, False, False, False)

    constraints = set(
        integration_session.scalars(
            text(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid='public.message_outbox'::regclass"
            )
        ).all()
    )
    assert constraints >= {
        "pk_message_outbox",
        "fk_message_outbox_challenge",
        "uq_message_outbox_idempotency_key",
        "uq_message_outbox_challenge_event",
        "ck_message_outbox_event_type",
        "ck_message_outbox_delivery_status",
        "ck_message_outbox_attempt_count",
        "ck_message_outbox_payload_object",
        "ck_message_outbox_timestamps",
        "ck_message_outbox_provider_reference_nonblank",
        "ck_message_outbox_published_sent_reference",
    }


def test_provider_reference_checks_reject_invalid_values_and_accept_delivery(
    migrated_integration_engine: Engine,
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(migrated_integration_engine)
    try:
        with Session(migrated_integration_engine) as session:
            with pytest.raises(IntegrityError) as blank_reference:
                with session.begin_nested():
                    session.execute(
                        text(
                            "UPDATE message_outbox SET provider_reference='   ' "
                            "WHERE id=:id"
                        ),
                        {"id": publication_id},
                    )
            assert (
                blank_reference.value.orig.diag.constraint_name
                == "ck_message_outbox_provider_reference_nonblank"
            )

            with pytest.raises(IntegrityError) as missing_sent_reference:
                with session.begin_nested():
                    session.execute(
                        text(
                            "UPDATE message_outbox SET delivery_status='sent', "
                            "sent_at=now() WHERE id=:id"
                        ),
                        {"id": publication_id},
                    )
            assert (
                missing_sent_reference.value.orig.diag.constraint_name
                == "ck_message_outbox_published_sent_reference"
            )

            session.execute(
                text(
                    "UPDATE message_outbox SET delivery_status='sent', "
                    "sent_at=now(), provider_reference=' poll-reference ' "
                    "WHERE id=:id"
                ),
                {"id": publication_id},
            )
            accepted = session.execute(
                text(
                    "SELECT delivery_status,provider_reference FROM message_outbox "
                    "WHERE id=:id AND challenge_id=:challenge"
                ),
                {"id": publication_id, "challenge": challenge_id},
            ).one()
            assert accepted.delivery_status == "sent"
            assert accepted.provider_reference == " poll-reference "
            session.rollback()
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def test_dispatch_retries_respect_delay_and_close_uses_stored_reference(
    migrated_integration_engine: Engine,
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(migrated_integration_engine)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    provider = FakeMessagingProvider()
    try:
        provider.fail_next(
            FakeOperation.PUBLISH_POLL, MessagingErrorCode.TEMPORARY_FAILURE
        )
        assert dispatch_outbox_events(sessions, provider) == 1
        first = _read_event(migrated_integration_engine, publication_id)
        assert first.delivery_status == "pending"
        assert first.attempt_count == 1
        assert first.last_error == "temporary_failure"
        assert first.available_at > datetime.now(UTC)
        assert _close_event_pending(migrated_integration_engine, challenge_id)

        provider.fail_next(
            FakeOperation.PUBLISH_POLL,
            MessagingErrorCode.RATE_LIMITED,
            retry_after_seconds=90,
        )
        _make_due(migrated_integration_engine, publication_id)
        before_retry = datetime.now(UTC)
        assert dispatch_outbox_events(sessions, provider) == 1
        limited = _read_event(migrated_integration_engine, publication_id)
        assert limited.delivery_status == "pending"
        assert limited.attempt_count == 2
        assert limited.last_error == "rate_limited"
        assert limited.available_at >= before_retry + timedelta(seconds=89)
        assert _close_event_pending(migrated_integration_engine, challenge_id)

        _make_due(migrated_integration_engine, publication_id)
        assert dispatch_outbox_events(sessions, provider) == 1
        sent = _read_event(migrated_integration_engine, publication_id)
        assert sent.delivery_status == "sent"
        assert sent.attempt_count == 3
        assert sent.provider_reference
        assert dispatch_outbox_events(sessions, provider) == 1
        close_call = provider.calls[-1]
        assert close_call.operation is FakeOperation.CLOSE_POLL
        assert close_call.request.poll_reference == sent.provider_reference
        assert (
            _read_event_by_type(
                migrated_integration_engine, challenge_id, "challenge_closed"
            ).delivery_status
            == "sent"
        )
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


@pytest.mark.parametrize(
    "error_code",
    [
        MessagingErrorCode.PERMANENT_FAILURE,
        MessagingErrorCode.CONFIGURATION_ERROR,
        MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME,
    ],
)
def test_nonretryable_and_unknown_delivery_failures_are_not_retried(
    migrated_integration_engine: Engine, error_code: MessagingErrorCode
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(migrated_integration_engine)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    provider = FakeMessagingProvider()
    try:
        provider.fail_next(FakeOperation.PUBLISH_POLL, error_code)
        assert dispatch_outbox_events(sessions, provider) == 1
        event = _read_event(migrated_integration_engine, publication_id)
        assert event.delivery_status == "failed"
        assert event.attempt_count == 1
        assert event.last_error == error_code.value
        assert dispatch_outbox_events(sessions, provider) == 0
        assert len(provider.calls) == 1
        assert _close_event_pending(migrated_integration_engine, challenge_id)
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def test_invalid_payload_is_terminal_without_provider_call(
    migrated_integration_engine: Engine,
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(migrated_integration_engine)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    provider = FakeMessagingProvider()
    try:
        with Session(migrated_integration_engine) as session:
            session.execute(
                text("UPDATE message_outbox SET payload='{}'::jsonb WHERE id=:id"),
                {"id": publication_id},
            )
            session.commit()
        assert dispatch_outbox_events(sessions, provider) == 1
        event = _read_event(migrated_integration_engine, publication_id)
        assert event.delivery_status == "failed"
        assert event.attempt_count == 1
        assert event.last_error == "invalid_outbox_payload"
        assert provider.calls == []
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def test_unexpected_provider_exception_leaves_delivery_for_reconciliation(
    migrated_integration_engine: Engine,
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(migrated_integration_engine)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)

    class UnexpectedProvider(FakeMessagingProvider):
        async def publish_poll(self, request):
            raise RuntimeError("provider response may have been lost")

    provider = UnexpectedProvider()
    try:
        with pytest.raises(RuntimeError, match="provider response"):
            dispatch_outbox_events(sessions, provider)
        event = _read_event(migrated_integration_engine, publication_id)
        assert event.delivery_status == "processing"
        assert event.attempt_count == 1
        assert event.last_error is None
        assert dispatch_outbox_events(sessions, provider) == 0
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def test_database_failure_after_provider_success_remains_processing(
    migrated_integration_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(migrated_integration_engine)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    provider = FakeMessagingProvider()

    def fail_finalization(*args, **kwargs):
        raise SQLAlchemyError("simulated finalization failure")

    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._record_success", fail_finalization
    )
    try:
        with pytest.raises(SQLAlchemyError, match="finalization"):
            dispatch_outbox_events(sessions, provider)
        assert len(provider.calls) == 1
        assert provider.calls[0].outcome.value == "accepted"
        event = _read_event(migrated_integration_engine, publication_id)
        assert event.delivery_status == "processing"
        assert event.attempt_count == 1
        assert event.last_error is None
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def test_concurrent_dispatchers_cannot_claim_one_event_twice(
    migrated_integration_engine: Engine,
) -> None:
    challenge_id, _publication_id = _create_dispatch_rows(migrated_integration_engine)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    delegate = FakeMessagingProvider()
    entered_provider = Event()
    release_provider = Event()

    class BlockingProvider(FakeMessagingProvider):
        async def publish_poll(self, request):
            entered_provider.set()
            assert release_provider.wait(timeout=10)
            return await delegate.publish_poll(request)

    provider = BlockingProvider()
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(dispatch_outbox_events, sessions, provider)
            assert entered_provider.wait(timeout=10)
            assert dispatch_outbox_events(sessions, provider) == 0
            release_provider.set()
            assert first.result(timeout=10) == 1
        assert len(delegate.calls) == 1
    finally:
        release_provider.set()
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def _create_dispatch_rows(engine: Engine) -> tuple[UUID, UUID]:
    with Session(engine) as session:
        fixture = session.execute(
            text(
                "SELECT c.id AS challenge_id,c.learning_group_id,q.id AS question_id "
                "FROM challenges c JOIN questions q ON q.id=c.question_id "
                "WHERE q.question_text='DC-57 outbox dispatch fixture' LIMIT 1"
            )
        ).first()
    if fixture is not None:
        challenge_id = fixture.challenge_id
        group_id = fixture.learning_group_id
        question_id = fixture.question_id
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM message_outbox WHERE challenge_id=:challenge"),
                {"challenge": challenge_id},
            )
    else:
        identity, group_id, question_id, challenge_id = (
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
        )
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO auth.users "
                    "(id,aud,role,email,raw_app_meta_data,raw_user_meta_data,created_at,"
                    "updated_at,is_anonymous) "
                    "VALUES (:id,'authenticated','authenticated',"
                    ":email,'{}','{}',now(),now(),false)"
                ),
                {"id": identity, "email": f"dc57-outbox-{identity}@example.test"},
            )
            connection.execute(
                text(
                    "INSERT INTO user_profiles(id,display_name) "
                    "VALUES (:id,'DC-57 test')"
                ),
                {"id": identity},
            )
            class_id = connection.execute(
                text(
                    "SELECT id FROM academic_classes "
                    "WHERE grade_level=3 AND status='active'"
                )
            ).scalar_one()
            subject_id = connection.execute(
                text("INSERT INTO subjects(name) VALUES (:name) RETURNING id"),
                {"name": f"DC-57 subject {identity}"},
            ).scalar_one()
            topic_id = connection.execute(
                text(
                    "INSERT INTO topics(subject_id,name) "
                    "VALUES (:subject,:name) RETURNING id"
                ),
                {"subject": subject_id, "name": f"DC-57 topic {identity}"},
            ).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO questions(id,topic_id,academic_class_id,question_text,"
                    "difficulty,created_by_user_profile_id) VALUES (:id,:topic,:class,"
                    "'DC-57 outbox dispatch fixture','easy',:owner)"
                ),
                {
                    "id": question_id,
                    "topic": topic_id,
                    "class": class_id,
                    "owner": identity,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO learning_groups(id,name,owner_user_profile_id,"
                    "academic_class_id) VALUES (:id,:name,:owner,:class)"
                ),
                {
                    "id": group_id,
                    "name": f"DC-57 group {identity}",
                    "owner": identity,
                    "class": class_id,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO challenges(id,learning_group_id,question_id,"
                    "created_by_user_profile_id,challenge_date,time_zone,closes_at) "
                    "VALUES (:id,:group,:question,:owner,current_date,'UTC',"
                    "now()+interval '1 day')"
                ),
                {
                    "id": challenge_id,
                    "group": group_id,
                    "question": question_id,
                    "owner": identity,
                },
            )

    with engine.begin() as connection:
        poll_request = PublishPollRequest(
            challenge_id=challenge_id,
            learning_group_id=group_id,
            question_id=question_id,
            question_text="DC-57 poll prompt",
            options=(
                PollOption(option_id=uuid4(), text="First", display_order=1),
                PollOption(option_id=uuid4(), text="Second", display_order=2),
            ),
            idempotency_key=f"dc57-publication-{challenge_id}",
        )
        connection.execute(
            text(
                "INSERT INTO message_outbox("
                "challenge_id,event_type,idempotency_key,payload) "
                "VALUES (:challenge,'challenge_published',:key,CAST(:payload AS jsonb))"
            ),
            {
                "challenge": challenge_id,
                "key": poll_request.idempotency_key,
                "payload": json.dumps(poll_request.model_dump(mode="json")),
            },
        )
        connection.execute(
            text(
                "INSERT INTO message_outbox("
                "challenge_id,event_type,idempotency_key,payload) "
                "VALUES (:challenge,'challenge_closed',:key,CAST(:payload AS jsonb))"
            ),
            {
                "challenge": challenge_id,
                "key": f"dc57-closure-{challenge_id}",
                "payload": json.dumps(
                    {
                        "challenge_id": str(challenge_id),
                        "learning_group_id": str(group_id),
                    }
                ),
            },
        )
    publication_id = _read_event_by_type(engine, challenge_id, "challenge_published").id
    return challenge_id, publication_id


def _read_event(engine: Engine, event_id: UUID):
    with Session(engine) as session:
        return session.execute(
            text(
                "SELECT id,delivery_status,attempt_count,available_at,last_error,"
                "provider_reference FROM message_outbox WHERE id=:id"
            ),
            {"id": event_id},
        ).one()


def _read_event_by_type(engine: Engine, challenge_id: UUID, event_type: str):
    with Session(engine) as session:
        return session.execute(
            text(
                "SELECT id,delivery_status,attempt_count,available_at,last_error,"
                "provider_reference FROM message_outbox "
                "WHERE challenge_id=:challenge AND event_type=:type"
            ),
            {"challenge": challenge_id, "type": event_type},
        ).one()


def _close_event_pending(engine: Engine, challenge_id: UUID) -> bool:
    return (
        _read_event_by_type(engine, challenge_id, "challenge_closed").delivery_status
        == "pending"
    )


def _make_due(engine: Engine, event_id: UUID) -> None:
    with Session(engine) as session:
        session.execute(
            text("UPDATE message_outbox SET available_at=now() WHERE id=:id"),
            {"id": event_id},
        )
        session.commit()


def _cleanup_dispatch_rows(engine: Engine, challenge_id: UUID) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM message_outbox WHERE challenge_id=:id"),
            {"id": challenge_id},
        )
