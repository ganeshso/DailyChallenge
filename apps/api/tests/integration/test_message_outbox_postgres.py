"""Guarded PostgreSQL checks for the DC-57 outbox schema and security."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.messaging.contracts import PollOption, PublishPollRequest
from app.modules.messaging.dispatcher import (
    dispatch_outbox_events,
    dispatch_telegram_outbox_events,
)
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError
from app.modules.messaging.providers.fake import FakeMessagingProvider, FakeOperation
from app.modules.messaging.providers.telegram import (
    TelegramMessagingProvider,
    _encode_reference,
    _PollReference,
)
from app.modules.messaging.telegram_client import (
    TelegramBotClient,
    TelegramHttpResponse,
)
from app.modules.telegram_groups import services as telegram_group_services
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile
from tests.integration_support.outbox import challenge_scoped_sessionmaker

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
    sessions = challenge_scoped_sessionmaker(
        migrated_integration_engine,
        challenge_id,
        expire_on_commit=False,
    )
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
    sessions = challenge_scoped_sessionmaker(
        migrated_integration_engine,
        challenge_id,
        expire_on_commit=False,
    )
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
    sessions = challenge_scoped_sessionmaker(
        migrated_integration_engine,
        challenge_id,
        expire_on_commit=False,
    )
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


def test_telegram_dispatch_persists_reference_and_closes_original_poll(
    migrated_integration_engine: Engine,
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(
        migrated_integration_engine,
        fixture_name=f"DC-62 Telegram success fixture {uuid4()}",
    )
    chat_id = _prepare_telegram_fixture(migrated_integration_engine, challenge_id)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    transport = _MockTelegramTransport()
    provider = _telegram_provider(sessions, transport)

    try:
        processed = dispatch_outbox_events(sessions, provider)
        assert processed >= 2, (
            processed,
            (
                _read_event(
                    migrated_integration_engine, publication_id
                ).delivery_status,
                _read_event(migrated_integration_engine, publication_id).last_error,
                _read_event(
                    migrated_integration_engine, publication_id
                ).provider_reference,
            ),
            _read_event_by_type(
                migrated_integration_engine, challenge_id, "challenge_closed"
            ).delivery_status,
            [method for method, _body in transport.calls],
        )

        publication = _read_event(migrated_integration_engine, publication_id)
        closure = _read_event_by_type(
            migrated_integration_engine, challenge_id, "challenge_closed"
        )
        assert publication.delivery_status == "sent"
        assert publication.provider_reference.startswith("telegram-poll:v1:")
        assert closure.delivery_status == "sent"
        assert [method for method, _body in transport.calls] == [
            "getMe",
            "sendPoll",
            "getMe",
            "stopPoll",
        ]
        assert transport.calls[1][1]["chat_id"] == chat_id
        assert transport.calls[3][1] == {"chat_id": chat_id, "message_id": 701}
        completed_state = tuple(
            (
                event.delivery_status,
                event.attempt_count,
                event.sent_at,
                event.provider_reference,
            )
            for event in (publication, closure)
        )
        call_count = len(transport.calls)
        # This is a post-closure repeat; it does not cover pre-closure retries.
        assert dispatch_outbox_events(sessions, provider) == 0
        assert len(transport.calls) == call_count
        repeated_state = tuple(
            (
                event.delivery_status,
                event.attempt_count,
                event.sent_at,
                event.provider_reference,
            )
            for event in (
                _read_event(migrated_integration_engine, publication_id),
                _read_event_by_type(
                    migrated_integration_engine, challenge_id, "challenge_closed"
                ),
            )
        )
        assert repeated_state == completed_state
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def test_telegram_dispatch_delivers_encouragement_to_original_poll_destination(
    migrated_integration_engine: Engine, monkeypatch
) -> None:
    challenge_id, _publication_id = _create_dispatch_rows(
        migrated_integration_engine,
        fixture_name=f"DC-81 encouragement {uuid4()}",
    )
    chat_id = _prepare_telegram_fixture(migrated_integration_engine, challenge_id)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    transport = _MockTelegramTransport()
    provider = _telegram_provider(sessions, transport)
    try:
        # Produce the immutable original publication association through the
        # real mocked Telegram dispatcher before inserting the DC-79 intent.
        dispatch_telegram_outbox_events(sessions, provider, limit=2)
        association_id = _read_association_id(migrated_integration_engine, challenge_id)
        assert association_id is not None
        event_id = uuid4()
        idempotency_key = f"participation-threshold-reached:{challenge_id}"
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO message_outbox(id,challenge_id,event_type,"
                    "idempotency_key,payload) VALUES (:id,:challenge,"
                    "'participation_threshold_reached',:key,CAST(:payload AS jsonb))"
                ),
                {
                    "id": event_id,
                    "challenge": challenge_id,
                    "key": idempotency_key,
                    "payload": json.dumps(
                        {
                            "challenge_id": str(challenge_id),
                            "learning_group_id": str(
                                _read_challenge_group_id(
                                    migrated_integration_engine, challenge_id
                                )
                            ),
                            "text": (
                                "Great participation in today's challenge! Keep it up."
                            ),
                            "idempotency_key": idempotency_key,
                        }
                    ),
                },
            )
        monkeypatch.setattr(
            "app.modules.messaging.dispatcher._participation_encouragement_is_due",
            lambda *_args, **_kwargs: True,
        )

        assert dispatch_telegram_outbox_events(sessions, provider, limit=1) == 1
        event = _read_event(migrated_integration_engine, event_id)
        assert event.delivery_status == "sent"
        assert event.attempt_count == 1
        assert event.provider_reference.startswith("telegram-message:v1:")
        assert [method for method, _body in transport.calls][-2:] == [
            "getMe",
            "sendMessage",
        ]
        assert transport.calls[-1][1] == {
            "chat_id": chat_id,
            "text": "Great participation in today's challenge! Keep it up.",
        }
        assert association_id is not None
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


@pytest.mark.parametrize("mapping_status", [None, "inactive"])
def test_telegram_publication_fails_closed_without_active_mapping(
    migrated_integration_engine: Engine, mapping_status: str | None
) -> None:
    fixture_name = f"DC-62 mapping {mapping_status} fixture {uuid4()}"
    challenge_id, publication_id = _create_dispatch_rows(
        migrated_integration_engine, fixture_name=fixture_name
    )
    _prepare_telegram_fixture(
        migrated_integration_engine, challenge_id, mapping_status=mapping_status
    )
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    transport = _MockTelegramTransport()

    try:
        assert (
            dispatch_outbox_events(sessions, _telegram_provider(sessions, transport))
            >= 1
        )

        event = _read_event(migrated_integration_engine, publication_id)
        assert event.delivery_status == "failed"
        assert event.last_error == "configuration_error"
        assert transport.calls == []
        assert _close_event_pending(migrated_integration_engine, challenge_id)
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


@pytest.mark.parametrize("terminal", ["closed", "expired"])
def test_closed_or_expired_publication_is_terminal_without_telegram_call(
    migrated_integration_engine: Engine, terminal: str
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(
        migrated_integration_engine,
        fixture_name=f"DC-62 {terminal} fixture {uuid4()}",
    )
    _prepare_telegram_fixture(
        migrated_integration_engine,
        challenge_id,
        closed=terminal == "closed",
        expired=terminal == "expired",
    )
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    transport = _MockTelegramTransport()

    assert (
        dispatch_outbox_events(sessions, _telegram_provider(sessions, transport)) >= 1
    )

    try:
        event = _read_event(migrated_integration_engine, publication_id)
        assert event.delivery_status == "failed"
        assert event.last_error == "stale_publication"
        assert transport.calls == []
        assert _close_event_pending(migrated_integration_engine, challenge_id)
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def test_telegram_dispatch_commits_before_delivery_and_guards_mapping_race(
    migrated_integration_engine: Engine,
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(
        migrated_integration_engine,
        fixture_name=f"DC-62 concurrent fixture {uuid4()}",
    )
    chat_id = _prepare_telegram_fixture(migrated_integration_engine, challenge_id)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    entered = Event()
    release = Event()

    def observe_claim() -> None:
        assert _read_event(
            migrated_integration_engine, publication_id
        ).delivery_status == ("processing")
        entered.set()
        assert release.wait(timeout=10)

    transport = _MockTelegramTransport(on_send_poll=observe_claim)
    provider = _telegram_provider(sessions, transport)
    with Session(migrated_integration_engine) as session:
        group_id, creator_id = session.execute(
            text(
                "SELECT learning_group_id,created_by_user_profile_id FROM challenges "
                "WHERE id=:id"
            ),
            {"id": challenge_id},
        ).one()

    def dispatch() -> int:
        return dispatch_outbox_events(sessions, provider)

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(dispatch)
            assert entered.wait(timeout=10)
            assert _close_event_pending(migrated_integration_engine, challenge_id)
            assert dispatch_outbox_events(sessions, provider) == 0
            with Session(migrated_integration_engine) as session:
                current = ActiveUserProfile(
                    UserProfile(id=creator_id, display_name="DC-62 Admin"),
                    frozenset({ApplicationRole.ADMIN}),
                )
                with pytest.raises(HTTPException) as blocked:
                    telegram_group_services.deactivate_mapping(
                        session, current, group_id
                    )
                assert getattr(blocked.value, "status_code", None) == 409
            release.set()
            assert first.result(timeout=10) == 2
        assert transport.calls[1][1]["chat_id"] == chat_id
        assert [method for method, _body in transport.calls].count("sendPoll") == 1
        assert _read_event(
            migrated_integration_engine, publication_id
        ).delivery_status == ("sent")
        assert (
            _read_event_by_type(
                migrated_integration_engine, challenge_id, "challenge_closed"
            ).delivery_status
            == "sent"
        )
    finally:
        release.set()
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def test_telegram_rate_limit_is_scheduled_and_ambiguous_publication_is_not_retried(
    migrated_integration_engine: Engine,
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(
        migrated_integration_engine,
        fixture_name=f"DC-62 retry fixture {uuid4()}",
    )
    _prepare_telegram_fixture(migrated_integration_engine, challenge_id)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    transport = _MockTelegramTransport(
        failures={
            "getMe": [TelegramHttpResponse(500, {}, b'{"ok":false}')],
            "sendPoll": [
                TelegramHttpResponse(
                    429,
                    {},
                    b'{"ok":false,"error_code":429,"parameters":{"retry_after":45}}',
                )
            ],
        }
    )
    provider = _telegram_provider(sessions, transport)

    try:
        assert dispatch_outbox_events(sessions, provider) >= 1
        limited = _read_event(migrated_integration_engine, publication_id)
        assert limited.attempt_count == 1
        assert limited.delivery_status == "pending"
        assert limited.last_error == "temporary_failure"
        assert limited.available_at >= datetime.now(UTC) + timedelta(seconds=29)

        _make_due(migrated_integration_engine, publication_id)
        assert dispatch_outbox_events(sessions, provider) >= 1
        limited = _read_event(migrated_integration_engine, publication_id)
        assert limited.attempt_count == 2
        assert limited.delivery_status == "pending"
        assert limited.last_error == "rate_limited"
        assert limited.available_at >= datetime.now(UTC) + timedelta(seconds=44)

        _make_due(migrated_integration_engine, publication_id)
        transport.failures["sendPoll"] = [OSError("simulated uncertain delivery")]
        assert dispatch_outbox_events(sessions, provider) >= 1
        ambiguous = _read_event(migrated_integration_engine, publication_id)
        assert ambiguous.delivery_status == "failed"
        assert ambiguous.attempt_count == 3
        assert ambiguous.last_error == "unknown_delivery_outcome"
        assert dispatch_outbox_events(sessions, provider) == 0
        assert (
            len([method for method, _body in transport.calls if method == "sendPoll"])
            == 2
        )
        assert _close_event_pending(migrated_integration_engine, challenge_id)
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def test_telegram_finalization_failure_leaves_publication_processing(
    migrated_integration_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(
        migrated_integration_engine,
        fixture_name=f"DC-62 finalization fixture {uuid4()}",
    )
    _prepare_telegram_fixture(migrated_integration_engine, challenge_id)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    transport = _MockTelegramTransport()
    provider = _telegram_provider(sessions, transport)

    def fail_finalization(*_args, **_kwargs) -> None:
        raise SQLAlchemyError("simulated result persistence failure")

    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._record_success", fail_finalization
    )
    try:
        with pytest.raises(SQLAlchemyError, match="result persistence"):
            dispatch_outbox_events(sessions, provider)
        assert [method for method, _body in transport.calls].count("sendPoll") == 1
        event = _read_event(migrated_integration_engine, publication_id)
        assert event.delivery_status == "processing"
        assert event.last_error is None
        assert _close_event_pending(migrated_integration_engine, challenge_id)
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


@pytest.mark.parametrize(
    "reference_kind",
    ["missing", "malformed", "wrong_provider", "mismatched_challenge"],
)
def test_telegram_closure_reference_is_validated_before_claim(
    migrated_integration_engine: Engine, reference_kind: str
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(
        migrated_integration_engine,
        fixture_name=f"DC-62 closure reference {reference_kind} {uuid4()}",
    )
    chat_id = _prepare_telegram_fixture(migrated_integration_engine, challenge_id)
    closure_id = _read_event_by_type(
        migrated_integration_engine, challenge_id, "challenge_closed"
    ).id
    if reference_kind == "missing":
        with Session(migrated_integration_engine) as session:
            session.execute(
                text(
                    "UPDATE message_outbox SET delivery_status='failed',"
                    "last_error='permanent_failure' WHERE id=:id"
                ),
                {"id": publication_id},
            )
            session.commit()
    else:
        reference_challenge_id = (
            uuid4() if reference_kind == "mismatched_challenge" else challenge_id
        )
        reference = _encode_reference(
            _PollReference(
                bot_id=123456789,
                chat_id=chat_id,
                challenge_id=reference_challenge_id,
                message_id=701,
                poll_id="poll-701",
            )
        )
        if reference_kind == "malformed":
            reference = "telegram-poll:v1:not-valid!"
        elif reference_kind == "wrong_provider":
            reference = "another-provider:v1:opaque"
        with Session(migrated_integration_engine) as session:
            session.execute(
                text(
                    "UPDATE message_outbox SET delivery_status='sent',sent_at=now(),"
                    "provider_reference=:reference WHERE id=:id"
                ),
                {"reference": reference, "id": publication_id},
            )
            session.commit()

    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    transport = _MockTelegramTransport()
    provider = _telegram_provider(sessions, transport)
    try:
        assert dispatch_telegram_outbox_events(sessions, provider) == 0
        closure = _read_event(migrated_integration_engine, closure_id)
        assert closure.delivery_status == "pending"
        assert closure.attempt_count == 0
        assert closure.last_error is None
        assert transport.calls == []

        valid_reference = _encode_reference(
            _PollReference(
                bot_id=123456789,
                chat_id=chat_id,
                challenge_id=challenge_id,
                message_id=701,
                poll_id="poll-701",
            )
        )
        with Session(migrated_integration_engine) as session:
            session.execute(
                text(
                    "UPDATE message_outbox SET delivery_status='sent',sent_at=now(),"
                    "last_error=NULL,provider_reference=:reference WHERE id=:id"
                ),
                {"reference": valid_reference, "id": publication_id},
            )
            session.commit()
        transport._polls[(chat_id, 701)] = "poll-701"

        assert dispatch_telegram_outbox_events(sessions, provider) == 1
        closure = _read_event(migrated_integration_engine, closure_id)
        assert closure.delivery_status == "sent"
        assert closure.attempt_count == 1
        assert [method for method, _body in transport.calls] == ["getMe", "stopPoll"]
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def test_blocked_telegram_closures_do_not_starve_later_eligible_event(
    migrated_integration_engine: Engine,
) -> None:
    fixtures: list[tuple[str, UUID, UUID, UUID, int | None]] = []
    fixture_kinds = (
        "unsent",
        "malformed",
        "wrong_provider",
        "mismatched_challenge",
        "eligible",
    )
    try:
        for index, kind in enumerate(fixture_kinds):
            challenge_id, publication_id = _create_dispatch_rows(
                migrated_integration_engine,
                fixture_name=f"DC-62 starvation {kind} {uuid4()}",
                clean_previous_dc62=index == 0,
            )
            chat_id = _prepare_telegram_fixture(
                migrated_integration_engine, challenge_id
            )
            closure_id = _read_event_by_type(
                migrated_integration_engine, challenge_id, "challenge_closed"
            ).id
            fixtures.append((kind, challenge_id, publication_id, closure_id, chat_id))
            if kind == "unsent":
                publication_status = "failed"
                reference = None
            else:
                publication_status = "sent"
                reference_challenge_id = (
                    uuid4() if kind == "mismatched_challenge" else challenge_id
                )
                reference = _encode_reference(
                    _PollReference(
                        bot_id=123456789,
                        chat_id=chat_id,
                        challenge_id=reference_challenge_id,
                        message_id=701,
                        poll_id=f"poll-{kind}",
                    )
                )
                if kind == "malformed":
                    reference = "telegram-poll:v1:bad!"
                elif kind == "wrong_provider":
                    reference = "other-provider:v1:opaque"
            with Session(migrated_integration_engine) as session:
                session.execute(
                    text(
                        "UPDATE message_outbox SET delivery_status=:status,"
                        "sent_at=CASE WHEN :status='sent' THEN now() ELSE NULL END,"
                        "last_error=CASE WHEN :status='failed' "
                        "THEN 'permanent_failure' ELSE NULL END,"
                        "provider_reference=:reference WHERE id=:id"
                    ),
                    {
                        "status": publication_status,
                        "reference": reference,
                        "id": publication_id,
                    },
                )
                session.execute(
                    text("UPDATE message_outbox SET created_at=:created WHERE id=:id"),
                    {
                        "created": datetime.now(UTC)
                        - timedelta(minutes=5)
                        + timedelta(seconds=index),
                        "id": closure_id,
                    },
                )
                session.commit()

        sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
        transport = _MockTelegramTransport()
        eligible_chat_id = fixtures[-1][4]
        assert eligible_chat_id is not None
        transport._polls[(eligible_chat_id, 701)] = "poll-eligible"
        provider = _telegram_provider(sessions, transport)

        assert dispatch_telegram_outbox_events(sessions, provider, limit=1) == 1
        for kind, _challenge_id, _publication_id, closure_id, _chat_id in fixtures:
            closure = _read_event(migrated_integration_engine, closure_id)
            if kind == "eligible":
                assert closure.delivery_status == "sent"
                assert closure.attempt_count == 1
            else:
                assert closure.delivery_status == "pending"
                assert closure.attempt_count == 0
                assert closure.last_error is None
        assert [method for method, _body in transport.calls] == ["getMe", "stopPoll"]
        assert transport.calls[-1][1] == {
            "chat_id": eligible_chat_id,
            "message_id": 701,
        }
    finally:
        for _kind, challenge_id, _publication_id, _closure_id, _chat_id in fixtures:
            _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


@pytest.mark.parametrize(
    ("enabled", "token"),
    [
        (False, "123456789:abcdefghijklmnopqrstuvwxyzABCDEFGH"),
        (True, None),
        (True, "malformed-token"),
    ],
)
def test_invalid_telegram_configuration_leaves_outbox_untouched(
    migrated_integration_engine: Engine,
    enabled: bool,
    token: str | None,
) -> None:
    challenge_id, publication_id = _create_dispatch_rows(
        migrated_integration_engine,
        fixture_name=f"DC-62 invalid config {uuid4()}",
    )
    _prepare_telegram_fixture(migrated_integration_engine, challenge_id)
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    transport = _MockTelegramTransport()
    settings = Settings(
        _env_file=None,
        telegram_enabled=enabled,
        telegram_bot_token=token,
    )
    provider = TelegramMessagingProvider(
        settings, sessions, TelegramBotClient(settings, transport)
    )

    try:
        with pytest.raises(MessagingProviderError) as failure:
            dispatch_outbox_events(sessions, provider)
        assert failure.value.code is MessagingErrorCode.CONFIGURATION_ERROR
        publication = _read_event(migrated_integration_engine, publication_id)
        closure = _read_event_by_type(
            migrated_integration_engine, challenge_id, "challenge_closed"
        )
        assert publication.delivery_status == "pending"
        assert publication.attempt_count == 0
        assert closure.delivery_status == "pending"
        assert closure.attempt_count == 0
        assert transport.calls == []
    finally:
        _cleanup_dispatch_rows(migrated_integration_engine, challenge_id)


def _create_dispatch_rows(
    engine: Engine,
    *,
    fixture_name: str = "DC-57 outbox dispatch fixture",
    clean_previous_dc62: bool = True,
) -> tuple[UUID, UUID]:
    if clean_previous_dc62:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "DELETE FROM provider_poll_associations "
                    "WHERE publication_outbox_id IN ("
                    "SELECT o.id FROM message_outbox o JOIN challenges c "
                    "ON c.id=o.challenge_id JOIN questions q ON q.id=c.question_id "
                    "WHERE q.question_text LIKE 'DC-62 %' AND NOT EXISTS ("
                    "SELECT 1 FROM provider_poll_closure_evidence e "
                    "WHERE e.challenge_id=c.id))"
                )
            )
            connection.execute(
                text(
                    "DELETE FROM message_outbox WHERE challenge_id IN ("
                    "SELECT c.id FROM challenges c JOIN questions q "
                    "ON q.id=c.question_id WHERE q.question_text LIKE 'DC-62 %' "
                    "AND NOT EXISTS (SELECT 1 FROM provider_poll_closure_evidence e "
                    "WHERE e.challenge_id=c.id))"
                )
            )
    with Session(engine) as session:
        fixture = session.execute(
            text(
                "SELECT c.id AS challenge_id,c.learning_group_id,q.id AS question_id "
                "FROM challenges c JOIN questions q ON q.id=c.question_id "
                "WHERE q.question_text=:fixture AND NOT EXISTS ("
                "SELECT 1 FROM provider_poll_closure_evidence e "
                "WHERE e.challenge_id=c.id) LIMIT 1"
            ),
            {"fixture": fixture_name},
        ).first()
    if fixture is not None:
        challenge_id = fixture.challenge_id
        group_id = fixture.learning_group_id
        question_id = fixture.question_id
        with engine.begin() as connection:
            connection.execute(
                text(
                    "DELETE FROM provider_poll_associations "
                    "WHERE publication_outbox_id IN "
                    "(SELECT id FROM message_outbox WHERE challenge_id=:challenge)"
                ),
                {"challenge": challenge_id},
            )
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
                    ":prompt,'easy',:owner)"
                ),
                {
                    "id": question_id,
                    "topic": topic_id,
                    "class": class_id,
                    "prompt": fixture_name,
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


def _prepare_telegram_fixture(
    engine: Engine,
    challenge_id: UUID,
    *,
    mapping_status: str | None = "active",
    expired: bool = False,
    closed: bool = False,
) -> int | None:
    chat_id = -uuid4().int % 1_000_000_000 - 10_000
    with engine.begin() as connection:
        challenge = connection.execute(
            text(
                "SELECT learning_group_id,question_id,created_by_user_profile_id,"
                "status,published_at FROM challenges WHERE id=:id"
            ),
            {"id": challenge_id},
        ).one()
        if challenge.status == "draft":
            participant = connection.execute(
                text(
                    "SELECT student_id FROM challenge_participants "
                    "WHERE challenge_id=:id LIMIT 1"
                ),
                {"id": challenge_id},
            ).scalar_one_or_none()
            if participant is None:
                student_id = uuid4()
                connection.execute(
                    text(
                        "INSERT INTO students(id,display_name,academic_class_id) "
                        "SELECT :student,'DC-62 Student',academic_class_id "
                        "FROM questions WHERE id=:question"
                    ),
                    {"student": student_id, "question": challenge.question_id},
                )
                connection.execute(
                    text(
                        "INSERT INTO challenge_participants("
                        "challenge_id,student_id,display_name_snapshot,"
                        "grade_level_snapshot) "
                        "SELECT :challenge,:student,'DC-62 Student',"
                        "ac.grade_level FROM questions q JOIN academic_classes ac "
                        "ON ac.id=q.academic_class_id WHERE q.id=:question"
                    ),
                    {
                        "challenge": challenge_id,
                        "student": student_id,
                        "question": challenge.question_id,
                    },
                )
            if expired:
                connection.execute(
                    text(
                        "UPDATE challenges SET status='published',"
                        "closes_at=now()-interval '1 minute',"
                        "published_at=now()-interval '2 minutes' WHERE id=:id"
                    ),
                    {"id": challenge_id},
                )
            else:
                connection.execute(
                    text(
                        "UPDATE challenges SET status='published',published_at=now() "
                        "WHERE id=:id"
                    ),
                    {"id": challenge_id},
                )
        if mapping_status is not None:
            connection.execute(
                text(
                    "INSERT INTO telegram_group_mappings("
                    "learning_group_id,telegram_chat_id,registration_status,"
                    "registered_by_user_profile_id) "
                    "VALUES (:group,:chat,:status,:owner) "
                    "ON CONFLICT (learning_group_id) DO UPDATE SET "
                    "telegram_chat_id=EXCLUDED.telegram_chat_id,"
                    "registration_status=EXCLUDED.registration_status"
                ),
                {
                    "group": challenge.learning_group_id,
                    "chat": chat_id,
                    "status": mapping_status,
                    "owner": challenge.created_by_user_profile_id,
                },
            )
    if closed:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE challenges SET status='closed',closed_at=GREATEST("
                    "now(),published_at+interval '1 second') WHERE id=:id "
                    "AND status='published'"
                ),
                {"id": challenge_id},
            )
    return chat_id if mapping_status is not None else None


class _MockTelegramTransport:
    def __init__(self, *, failures=None, on_send_poll=None) -> None:
        self.failures = failures or {}
        self.on_send_poll = on_send_poll
        self.calls: list[tuple[str, dict[str, object]]] = []
        self._polls: dict[tuple[int, int], str] = {}
        self._next_message_id = 701

    def post_json(
        self,
        url: str,
        *,
        timeout_seconds: int,
        follow_redirects: bool,
        json_body: dict[str, object] | None = None,
    ) -> TelegramHttpResponse:
        assert timeout_seconds == 10
        assert follow_redirects is False
        method = url.rsplit("/", maxsplit=1)[-1]
        body = dict(json_body or {})
        self.calls.append((method, body))
        if method == "sendPoll" and self.on_send_poll is not None:
            self.on_send_poll()
        pending_failures = self.failures.get(method, [])
        if pending_failures:
            failure = pending_failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return failure
        if method == "getMe":
            response_body = {
                "ok": True,
                "result": {
                    "id": 123456789,
                    "is_bot": True,
                    "username": "daily_challenge_test_bot",
                },
            }
        elif method == "sendPoll":
            message_id = self._next_message_id
            self._next_message_id += 1
            poll_id = f"poll-{message_id}-{uuid4().hex}"
            chat_id = int(body["chat_id"])
            self._polls[(chat_id, message_id)] = poll_id
            response_body = {
                "ok": True,
                "result": {
                    "message_id": message_id,
                    "chat": {"id": chat_id},
                    "poll": {
                        "id": poll_id,
                        "options": [
                            {
                                "text": option["text"],
                                "persistent_id": f"{poll_id}-option-{index}",
                            }
                            for index, option in enumerate(body["options"])
                        ],
                    },
                },
            }
        elif method == "stopPoll":
            chat_id = int(body["chat_id"])
            message_id = int(body["message_id"])
            response_body = {
                "ok": True,
                "result": {
                    "id": self._polls[(chat_id, message_id)],
                    "is_closed": True,
                },
            }
        else:
            response_body = {
                "ok": True,
                "result": {"message_id": 702, "chat": {"id": body["chat_id"]}},
            }
        return TelegramHttpResponse(200, {}, json.dumps(response_body).encode())


def _telegram_provider(sessions, transport: _MockTelegramTransport):
    settings = Settings(
        _env_file=None,
        telegram_enabled=True,
        telegram_bot_token="123456789:abcdefghijklmnopqrstuvwxyzABCDEFGH",
    )
    return TelegramMessagingProvider(
        settings, sessions, TelegramBotClient(settings, transport)
    )


def _read_event(engine: Engine, event_id: UUID):
    with Session(engine) as session:
        return session.execute(
            text(
                "SELECT id,delivery_status,attempt_count,available_at,sent_at,"
                "last_error,"
                "provider_reference FROM message_outbox WHERE id=:id"
            ),
            {"id": event_id},
        ).one()


def _read_event_by_type(engine: Engine, challenge_id: UUID, event_type: str):
    with Session(engine) as session:
        return session.execute(
            text(
                "SELECT id,delivery_status,attempt_count,available_at,sent_at,"
                "last_error,"
                "provider_reference FROM message_outbox "
                "WHERE challenge_id=:challenge AND event_type=:type"
            ),
            {"challenge": challenge_id, "type": event_type},
        ).one()


def _read_association_id(engine: Engine, challenge_id: UUID) -> UUID | None:
    with Session(engine) as session:
        return session.execute(
            text(
                "SELECT id FROM provider_poll_associations "
                "WHERE challenge_id=:challenge"
            ),
            {"challenge": challenge_id},
        ).scalar_one_or_none()


def _read_challenge_group_id(engine: Engine, challenge_id: UUID) -> UUID:
    with Session(engine) as session:
        return session.execute(
            text("SELECT learning_group_id FROM challenges WHERE id=:challenge"),
            {"challenge": challenge_id},
        ).scalar_one()


def _close_event_pending(engine: Engine, challenge_id: UUID) -> bool:
    return (
        _read_event_by_type(engine, challenge_id, "challenge_closed").delivery_status
        == "pending"
    )


def _make_due(engine: Engine, event_id: UUID) -> None:
    with Session(engine) as session:
        session.execute(
            text(
                "UPDATE message_outbox SET available_at=now()-interval '1 second' "
                "WHERE id=:id"
            ),
            {"id": event_id},
        )
        session.commit()


def _cleanup_dispatch_rows(engine: Engine, challenge_id: UUID) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "DELETE FROM provider_poll_associations "
                "WHERE publication_outbox_id IN "
                "(SELECT id FROM message_outbox WHERE challenge_id=:id)"
            ),
            {"id": challenge_id},
        )
        connection.execute(
            text("DELETE FROM message_outbox WHERE challenge_id=:id"),
            {"id": challenge_id},
        )
