"""Unit tests for Telegram-specific outbox claim ordering and context handoff."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.modules.automation import runtime as automation_runtime
from app.modules.messaging.contracts import (
    GroupMessageRequest,
    MessageResult,
    PollOption,
    PublishPollRequest,
    PublishPollResult,
)
from app.modules.messaging.dispatcher import (
    _claim_telegram_publication,
    _ClaimedEvent,
    _ClaimedTelegramGroupMessage,
    _ClaimedTelegramPublication,
    _dispatch_automation_bounded,
    _ensure_unsubmitted_claim_has_delivery_budget,
    _GroupMessageCandidate,
    _PublicationCandidate,
    _record_private_message_failure,
    dispatch_telegram_outbox_events,
)
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError
from app.modules.messaging.providers.telegram import TelegramDispatchContext
from app.modules.messaging.telegram_dispatch import main


def _request() -> PublishPollRequest:
    return PublishPollRequest(
        challenge_id=uuid4(),
        learning_group_id=uuid4(),
        question_id=uuid4(),
        question_text="Prompt",
        options=(
            PollOption(option_id=uuid4(), text="A", display_order=1),
            PollOption(option_id=uuid4(), text="B", display_order=2),
        ),
        idempotency_key="challenge-published:test",
    )


def test_private_retry_is_bounded_and_ambiguous_delivery_is_not_retried() -> None:
    temporary = MessagingProviderError(MessagingErrorCode.TEMPORARY_FAILURE)
    event = SimpleNamespace(
        attempt_count=1,
        delivery_status="processing",
        claimed_at=datetime.now(UTC),
        sent_at=None,
        last_error=None,
        available_at=datetime.now(UTC),
    )
    _record_private_message_failure(event, temporary)
    assert event.delivery_status == "pending"
    assert event.last_error == "temporary_failure"
    assert event.available_at > datetime.now(UTC)

    event.attempt_count = 5
    event.delivery_status = "processing"
    _record_private_message_failure(event, temporary)
    assert event.delivery_status == "failed"
    assert event.last_error == "temporary_failure"

    event.attempt_count = 1
    event.delivery_status = "processing"
    ambiguous = MessagingProviderError(MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME)
    _record_private_message_failure(event, ambiguous)
    assert event.delivery_status == "failed"
    assert event.last_error == "unknown_delivery_outcome"


def test_publication_claim_locks_group_mapping_then_outbox(monkeypatch) -> None:
    request = _request()
    event = SimpleNamespace(
        id=uuid4(),
        challenge_id=request.challenge_id,
        event_type="challenge_published",
        delivery_status="pending",
        available_at=datetime.now(UTC) - timedelta(seconds=1),
        attempt_count=0,
        claimed_at=None,
        sent_at=None,
        payload=request.model_dump(mode="json"),
        idempotency_key=request.idempotency_key,
    )
    group = SimpleNamespace(id=request.learning_group_id, status="active")
    mapping = SimpleNamespace(telegram_chat_id=-10055, registration_status="active")
    challenge = SimpleNamespace(
        id=request.challenge_id,
        learning_group_id=request.learning_group_id,
        question_id=request.question_id,
        status="published",
        closes_at=datetime.now(UTC) + timedelta(hours=1),
    )
    steps: list[str] = []

    class Session:
        scalar_count = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def scalar(self, _statement):
            self.scalar_count += 1
            steps.append("challenge-read" if self.scalar_count == 1 else "outbox-lock")
            return challenge if self.scalar_count == 1 else event

        def commit(self):
            steps.append("commit")

        def rollback(self):
            steps.append("rollback")

    class Sessions:
        def __call__(self):
            return Session()

    monkeypatch.setattr(
        "app.modules.messaging.dispatcher.group_repository.get_group",
        lambda *_args, **_kwargs: steps.append("group-lock") or group,
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher.telegram_group_repository.get_mapping",
        lambda *_args, **_kwargs: steps.append("mapping-lock") or mapping,
    )

    claimed, terminal = _claim_telegram_publication(
        Sessions(),
        _PublicationCandidate(event.id, challenge.id, group.id),
    )

    assert terminal is False
    assert claimed is not None
    assert steps == [
        "group-lock",
        "mapping-lock",
        "challenge-read",
        "outbox-lock",
        "commit",
    ]
    assert claimed.dispatch_context.chat_id == mapping.telegram_chat_id
    assert event.delivery_status == "processing"
    assert event.attempt_count == 1


def test_publication_claim_rejects_expired_new_policy_deadline(monkeypatch) -> None:
    closes_at = datetime.now(UTC) + timedelta(seconds=3)
    request = _request().model_copy(update={"closes_at": closes_at})
    event = SimpleNamespace(
        id=uuid4(),
        challenge_id=request.challenge_id,
        event_type="challenge_published",
        delivery_status="pending",
        available_at=datetime.now(UTC) - timedelta(seconds=1),
        attempt_count=0,
        claimed_at=None,
        sent_at=None,
        payload=request.model_dump(mode="json"),
        idempotency_key=request.idempotency_key,
        last_error=None,
    )
    group = SimpleNamespace(id=request.learning_group_id, status="active")
    mapping = SimpleNamespace(telegram_chat_id=-10055, registration_status="active")
    challenge = SimpleNamespace(
        id=request.challenge_id,
        learning_group_id=request.learning_group_id,
        question_id=request.question_id,
        status="published",
        closes_at=closes_at,
        lifecycle_policy_version="participation-v1",
    )

    class Session:
        scalar_count = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def scalar(self, _statement):
            self.scalar_count += 1
            return challenge if self.scalar_count == 1 else event

        def commit(self):
            return None

        def rollback(self):
            return None

    class Sessions:
        def __call__(self):
            return Session()

    monkeypatch.setattr(
        "app.modules.messaging.dispatcher.group_repository.get_group",
        lambda *_args, **_kwargs: group,
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher.telegram_group_repository.get_mapping",
        lambda *_args, **_kwargs: mapping,
    )

    claimed, terminal = _claim_telegram_publication(
        Sessions(), _PublicationCandidate(event.id, challenge.id, group.id)
    )

    assert claimed is None
    assert terminal is True
    assert event.delivery_status == "failed"
    assert event.last_error == MessagingErrorCode.STALE_PUBLICATION.value


def test_dispatch_passes_context_only_after_claim_commit(monkeypatch) -> None:
    request = _request()
    context = TelegramDispatchContext(
        request.challenge_id, request.learning_group_id, -10055
    )
    event = _ClaimedEvent(
        uuid4(),
        request.challenge_id,
        "challenge_published",
        request.idempotency_key,
        request.model_dump(mode="json"),
        None,
    )
    claimed = _ClaimedTelegramPublication(event, request, context)
    committed = False
    delivered: list[object] = []

    class Provider:
        requires_locked_publication_dispatch = True

        async def publish_poll(self, actual_request, *, dispatch_context):
            assert committed is True
            assert actual_request == request
            assert dispatch_context == context
            delivered.append(dispatch_context)
            return PublishPollResult(
                poll_reference="fake-reference",
                provider="fake",
                provider_account_id="fake-account",
                provider_poll_id="fake-poll",
                provider_chat_id="fake-chat",
                provider_message_id="fake-message",
                option_id_order=tuple(option.option_id for option in request.options),
            )

    def claim(*_args, **_kwargs):
        nonlocal committed
        committed = True
        return claimed, False

    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._publication_candidates",
        lambda *_args, **_kwargs: [
            _PublicationCandidate(
                event.id, request.challenge_id, request.learning_group_id
            )
        ],
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._claim_telegram_publication", claim
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._record_success",
        lambda *_args, **_kwargs: delivered.append("recorded"),
    )

    assert dispatch_telegram_outbox_events(lambda: None, Provider(), limit=1) == 1
    assert delivered == [context, "recorded"]


def test_dispatch_sends_claimed_final_group_explanation_after_commit(
    monkeypatch,
) -> None:
    challenge_id = uuid4()
    group_id = uuid4()
    event_id = uuid4()
    association_id = uuid4()
    idempotency_key = f"final-group-explanation:{challenge_id}"
    request = GroupMessageRequest(
        challenge_id=challenge_id,
        learning_group_id=group_id,
        text="Approved explanation.",
        idempotency_key=idempotency_key,
    )
    event = _ClaimedEvent(
        event_id,
        challenge_id,
        "final_group_explanation",
        idempotency_key,
        {
            "challenge_id": str(challenge_id),
            "learning_group_id": str(group_id),
            "provider_poll_association_id": str(association_id),
            "text": request.text,
            "idempotency_key": idempotency_key,
        },
        "original-poll-reference",
    )
    context = TelegramDispatchContext(challenge_id, group_id, -10055, 123456789)
    claimed = _ClaimedTelegramGroupMessage(event, request, context)
    committed = False
    outcomes: list[object] = []

    class Provider:
        requires_locked_publication_dispatch = True

        async def send_group_message(self, actual_request, *, dispatch_context):
            assert committed is True
            assert actual_request == request
            assert dispatch_context == context
            return MessageResult(message_reference="telegram-message:v1:-10055:702")

    def claim(*_args, **_kwargs):
        nonlocal committed
        committed = True
        return claimed

    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._publication_candidates",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._group_message_candidates",
        lambda *_args, **_kwargs: [
            _GroupMessageCandidate(event_id, challenge_id, group_id)
        ],
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._claim_telegram_group_message", claim
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._record_success",
        lambda *_args: outcomes.append("recorded"),
    )

    assert dispatch_telegram_outbox_events(lambda: None, Provider(), limit=1) == 1
    assert outcomes == ["recorded"]


def test_automation_dispatch_rotates_past_blocked_family_and_attempts_once(
    monkeypatch,
) -> None:
    publication_id = uuid4()
    blocked_group_id = uuid4()
    group_event_id = uuid4()
    challenge_id = uuid4()
    group_id = uuid4()
    request = GroupMessageRequest(
        challenge_id=challenge_id,
        learning_group_id=group_id,
        text="Participation encouragement.",
        idempotency_key=f"participation-threshold:{challenge_id}",
    )
    context = TelegramDispatchContext(challenge_id, group_id, -10055, 123456789)
    claimed = _ClaimedTelegramGroupMessage(
        _ClaimedEvent(
            group_event_id,
            challenge_id,
            "participation_threshold_reached",
            request.idempotency_key,
            {"text": request.text},
            None,
        ),
        request,
        context,
    )
    attempted = []
    recorded = []
    page_calls = []
    checkpoints = []

    class Provider:
        requires_locked_publication_dispatch = True

        async def send_group_message(self, actual_request, *, dispatch_context):
            attempted.append((actual_request, dispatch_context))
            return MessageResult(message_reference="telegram-message:v1:-10055:702")

    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._automation_event_ids",
        lambda _sessions, family, _filter, limit: (
            page_calls.append((family, limit))
            or (
                [publication_id]
                if family == "publication"
                else [blocked_group_id, group_event_id]
                if family == "group"
                else []
            )
        ),
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._advance_outbox_candidate",
        lambda _sessions, family, event_id: checkpoints.append((family, event_id)),
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._publication_candidates",
        lambda *_args, **_kwargs: [
            _PublicationCandidate(publication_id, challenge_id, group_id)
        ],
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._claim_telegram_publication",
        lambda *_args, **_kwargs: (None, False),
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._closure_candidates",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._group_message_candidates",
        lambda *_args, **_kwargs: [
            _GroupMessageCandidate(group_event_id, challenge_id, group_id)
        ],
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._claim_telegram_group_message",
        lambda *_args, **_kwargs: claimed,
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._record_success",
        lambda *_args: recorded.append(True),
    )

    count = _dispatch_automation_bounded(
        lambda: None,
        Provider(),
        candidate_limit=100,
        attempt_limit=1,
        family_order=("publication", "closure", "group", "private", "other"),
    )

    assert count == 1
    assert attempted == [(request, context)]
    assert recorded == [True]
    assert page_calls == [("publication", 100), ("closure", 100), ("group", 100)]
    assert checkpoints == [
        ("publication", publication_id),
        ("group", blocked_group_id),
        ("group", group_event_id),
    ]


def test_empty_automation_candidate_page_never_runs_unrestricted_discovery():
    class NoSession:
        def __call__(self):
            raise AssertionError("empty ID page must not query for unrestricted rows")

    sessions = NoSession()
    from app.modules.messaging.dispatcher import (
        _closure_candidates,
        _group_message_candidates,
        _private_message_candidates,
        _publication_candidates,
    )

    assert _publication_candidates(sessions, limit=10, candidate_ids=()) == []
    assert _closure_candidates(sessions, limit=10, candidate_ids=()) == []
    assert _group_message_candidates(sessions, limit=10, candidate_ids=()) == []
    assert _private_message_candidates(sessions, limit=10, candidate_ids=()) == []


def test_outbox_page_read_does_not_checkpoint_unexamined_candidates(monkeypatch):
    from app.modules.messaging.dispatcher import _automation_event_ids

    ids = [uuid4(), uuid4(), uuid4()]

    class Session:
        def get(self, *_args):
            return SimpleNamespace(last_candidate_id=None)

        def scalars(self, *_args):
            return SimpleNamespace(all=lambda: ids)

        def rollback(self):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    def checkpoint_must_not_run(*_args):
        raise AssertionError("page discovery cannot checkpoint unexamined IDs")

    monkeypatch.setattr(
        "app.modules.messaging.dispatcher.advance_candidate_cursor",
        checkpoint_must_not_run,
    )

    assert _automation_event_ids(lambda: Session(), "group", True, 3) == ids


def test_outbox_page_rotates_across_wraparound_in_candidate_order():
    from app.modules.messaging.dispatcher import _automation_event_ids

    ids = [uuid4(), uuid4(), uuid4()]

    class Session:
        def __init__(self):
            self.reads = 0

        def get(self, *_args):
            return SimpleNamespace(last_candidate_id=str(ids[1]))

        def scalars(self, *_args):
            self.reads += 1
            page = [ids[2]] if self.reads == 1 else ids[:2]
            return SimpleNamespace(all=lambda: page)

        def rollback(self):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    assert (
        _automation_event_ids(lambda: Session(), "private", True, 3)
        == ids[2:] + ids[:2]
    )


def test_outbox_deadline_is_checked_before_claim(monkeypatch):
    event_id = uuid4()
    claimed = []
    token = automation_runtime.begin_run_window(0.0)
    monkeypatch.setattr(automation_runtime, "monotonic", lambda: 35.0)
    try:
        monkeypatch.setattr(
            "app.modules.messaging.dispatcher._automation_event_ids",
            lambda *_args: [event_id],
        )
        monkeypatch.setattr(
            "app.modules.messaging.dispatcher._advance_outbox_candidate",
            lambda *_args: claimed.append("checkpoint"),
        )

        class Provider:
            requires_locked_publication_dispatch = True

        with pytest.raises(automation_runtime.AutomationDeadlineReached):
            _dispatch_automation_bounded(
                lambda: None,
                Provider(),
                candidate_limit=100,
                attempt_limit=1,
                family_order=("publication",),
            )

        assert claimed == []
    finally:
        automation_runtime.end_run_window(token)


def test_deadline_during_claim_rolls_back_before_provider_submission(monkeypatch):
    event_id = uuid4()
    challenge_id = uuid4()
    event = SimpleNamespace(
        id=event_id,
        challenge_id=challenge_id,
        event_type="challenge_closed",
        idempotency_key="challenge-closed:test",
        payload={},
        delivery_status="pending",
        available_at=datetime.now(UTC),
        attempt_count=0,
        claimed_at=None,
        sent_at=None,
    )
    original = {
        "delivery_status": event.delivery_status,
        "attempt_count": event.attempt_count,
        "claimed_at": event.claimed_at,
        "sent_at": event.sent_at,
    }

    class Session:
        def __init__(self):
            self.reads = 0

        def scalar(self, *_args, **_kwargs):
            self.reads += 1
            return event if self.reads == 1 else "original-poll-reference"

        def commit(self):
            raise AssertionError("deadline must be checked before claim commit")

        def rollback(self):
            for name, value in original.items():
                setattr(event, name, value)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, *_args):
            if exc_type is not None:
                self.rollback()
            return None

    class Provider:
        requires_locked_publication_dispatch = True

        async def close_poll(self, *_args, **_kwargs):
            raise AssertionError("provider must not be called after claim deadline")

    clock_reads = iter([34.0, 34.0, 45.0])
    token = automation_runtime.begin_run_window(0.0)
    monkeypatch.setattr(
        automation_runtime, "monotonic", lambda: next(clock_reads, 45.0)
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._automation_event_ids",
        lambda *_args: [event_id],
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._closure_candidates",
        lambda *_args, **_kwargs: [(event_id, challenge_id)],
    )
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher.validate_poll_reference", lambda *_args: None
    )
    checkpoints = []
    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._advance_outbox_candidate",
        lambda *_args: checkpoints.append(True),
    )
    try:
        with pytest.raises(automation_runtime.AutomationDeadlineReached):
            _dispatch_automation_bounded(
                lambda: Session(),
                Provider(),
                candidate_limit=100,
                attempt_limit=1,
                family_order=("closure",),
            )
    finally:
        automation_runtime.end_run_window(token)

    assert event.delivery_status == "pending"
    assert event.attempt_count == 0
    assert event.claimed_at is None
    assert checkpoints == []


def test_deadline_after_claim_commit_releases_unsubmitted_event(monkeypatch):
    event = SimpleNamespace(
        id=uuid4(),
        delivery_status="processing",
        attempt_count=1,
        claimed_at=datetime.now(UTC),
    )

    class Session:
        def execute(self, *_args, **_kwargs):
            event.delivery_status = "pending"
            event.attempt_count = 0
            event.claimed_at = None
            return SimpleNamespace(rowcount=1)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    class Factory:
        def begin(self):
            return Session()

    token = automation_runtime.begin_run_window(0.0)
    monkeypatch.setattr(automation_runtime, "monotonic", lambda: 45.0)
    try:
        with pytest.raises(automation_runtime.AutomationDeadlineReached):
            _ensure_unsubmitted_claim_has_delivery_budget(Factory(), event.id)
    finally:
        automation_runtime.end_run_window(token)

    assert event.delivery_status == "pending"
    assert event.attempt_count == 0
    assert event.claimed_at is None


@pytest.mark.parametrize(
    "settings",
    [
        Settings(_env_file=None, telegram_enabled=False),
        Settings(_env_file=None, telegram_enabled=True, telegram_bot_token=None),
        Settings(
            _env_file=None,
            telegram_enabled=True,
            telegram_bot_token="not-a-token",
        ),
    ],
)
def test_manual_command_rejects_invalid_configuration_before_database_or_http(
    monkeypatch, capsys, settings
) -> None:
    monkeypatch.setattr(
        "app.modules.messaging.telegram_dispatch.get_settings", lambda: settings
    )

    def database_must_not_be_initialized(*_args, **_kwargs):
        raise AssertionError("database must not be initialized for invalid config")

    monkeypatch.setattr(
        "app.modules.messaging.telegram_dispatch.get_session_factory",
        database_must_not_be_initialized,
    )

    assert main([]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "Telegram dispatch failed: configuration_error." in output.err


def test_dispatch_configuration_preflight_runs_before_event_discovery(
    monkeypatch,
) -> None:
    class Provider:
        requires_locked_publication_dispatch = True

        def ensure_dispatch_configuration(self):
            raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)

    def event_discovery_must_not_run(*_args, **_kwargs):
        raise AssertionError("outbox event discovery must not run")

    monkeypatch.setattr(
        "app.modules.messaging.dispatcher._publication_candidates",
        event_discovery_must_not_run,
    )

    with pytest.raises(MessagingProviderError) as failure:
        dispatch_telegram_outbox_events(lambda: None, Provider())
    assert failure.value.code is MessagingErrorCode.CONFIGURATION_ERROR
