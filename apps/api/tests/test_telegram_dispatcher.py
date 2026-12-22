"""Unit tests for Telegram-specific outbox claim ordering and context handoff."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from app.modules.messaging.contracts import (
    PollOption,
    PublishPollRequest,
    PublishPollResult,
)
from app.modules.messaging.dispatcher import (
    _claim_telegram_publication,
    _ClaimedEvent,
    _ClaimedTelegramPublication,
    _PublicationCandidate,
    dispatch_telegram_outbox_events,
)
from app.modules.messaging.providers.telegram import TelegramDispatchContext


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
            return PublishPollResult(poll_reference="telegram-poll:v1:valid")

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
