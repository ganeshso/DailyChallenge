"""Mocked Telegram provider tests; these tests never call the Bot API."""

import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.modules.messaging.contracts import (
    ClosePollRequest,
    GroupMessageRequest,
    PollOption,
    PrivateMessageDispatchContext,
    PrivateMessageRequest,
    PublishPollRequest,
)
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError
from app.modules.messaging.providers.telegram import (
    TelegramDispatchContext,
    TelegramMessagingProvider,
)
from app.modules.messaging.telegram_client import TelegramPollSent


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.poll = TelegramPollSent(
            -10055, 71, "poll-abc", ("persistent-a", "persistent-b")
        )
        self.bot_id = 12345

    def ensure_configured(self) -> None:
        self.calls.append(("configured",))

    def verify_connectivity(self) -> SimpleNamespace:
        self.calls.append(("getMe",))
        return SimpleNamespace(bot_id=self.bot_id)

    def send_poll(
        self, chat_id: int, question: str, options: tuple[str, ...], closes_at=None
    ):
        self.calls.append(("sendPoll", chat_id, question, options, closes_at))
        return self.poll

    def stop_poll(self, chat_id: int, message_id: int, poll_id: str) -> None:
        self.calls.append(("stopPoll", chat_id, message_id, poll_id))

    def send_message(self, chat_id: int, text: str) -> SimpleNamespace:
        self.calls.append(("sendMessage", chat_id, text))
        return SimpleNamespace(chat_id=chat_id, message_id=72)


def _session_factory(mapping: object | None = None):
    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def scalar(self, _statement):
            return mapping

    return Session


def _request() -> PublishPollRequest:
    return PublishPollRequest(
        challenge_id=uuid4(),
        learning_group_id=uuid4(),
        question_id=uuid4(),
        question_text="Which is first?",
        options=(
            PollOption(option_id=uuid4(), text="Second", display_order=2),
            PollOption(option_id=uuid4(), text="First", display_order=1),
        ),
        idempotency_key="publish-1",
    )


def _provider(client: _Client, mapping: object | None = None):
    return TelegramMessagingProvider(
        Settings(
            _env_file=None,
            telegram_enabled=True,
            telegram_bot_token="123456789:abcdefghijklmnopqrstuvwxyzABCDEFGH",
        ),
        _session_factory(mapping),  # type: ignore[arg-type]
        client,  # type: ignore[arg-type]
    )


def test_publish_uses_captured_destination_and_stable_regular_poll_content() -> None:
    request = _request()
    client = _Client()
    context = TelegramDispatchContext(
        request.challenge_id, request.learning_group_id, -10055
    )

    result = asyncio.run(
        _provider(client).publish_poll(request, dispatch_context=context)
    )

    assert result.poll_reference.startswith("telegram-poll:v1:")
    assert result.provider == "telegram"
    assert result.option_id_order == tuple(
        option.option_id for option in request.options
    )
    assert result.provider_option_id_map == {
        "persistent-a": request.options[0].option_id,
        "persistent-b": request.options[1].option_id,
    }
    assert client.calls == [
        ("configured",),
        ("getMe",),
        ("sendPoll", -10055, "Which is first?", ("First", "Second"), None),
    ]


def test_publish_passes_frozen_deadline_to_telegram_client() -> None:
    request = _request().model_copy(
        update={"closes_at": datetime.now(UTC) + timedelta(minutes=60)}
    )
    client = _Client()
    asyncio.run(
        _provider(client).publish_poll(
            request,
            dispatch_context=TelegramDispatchContext(
                request.challenge_id, request.learning_group_id, -10055
            ),
        )
    )
    send = next(call for call in client.calls if call[0] == "sendPoll")
    assert send[-1] == request.closes_at


def test_missing_or_inactive_mapping_fails_closed() -> None:
    request = _request()
    for mapping in (
        None,
        SimpleNamespace(registration_status="inactive", telegram_chat_id=-1),
    ):
        client = _Client()
        with pytest.raises(MessagingProviderError) as caught:
            asyncio.run(_provider(client, mapping).publish_poll(request))
        assert caught.value.code is MessagingErrorCode.CONFIGURATION_ERROR
        assert not any(call[0] == "sendPoll" for call in client.calls)


@pytest.mark.parametrize(
    "question,option_count,option_length",
    [("q" * 301, 2, 1), ("question", 13, 1), ("question", 2, 101)],
)
def test_incompatible_poll_content_is_rejected_before_network(
    question: str, option_count: int, option_length: int
) -> None:
    request = _request().model_copy(
        update={
            "question_text": question,
            "options": tuple(
                PollOption(option_id=uuid4(), text="x" * option_length, display_order=i)
                for i in range(1, option_count + 1)
            ),
        }
    )
    client = _Client()
    context = TelegramDispatchContext(
        request.challenge_id, request.learning_group_id, -10055
    )
    with pytest.raises(MessagingProviderError) as caught:
        asyncio.run(_provider(client).publish_poll(request, dispatch_context=context))
    assert caught.value.code is MessagingErrorCode.PERMANENT_FAILURE
    assert not any(call[0] in {"getMe", "sendPoll"} for call in client.calls)


def test_close_uses_historical_destination_after_mapping_changes() -> None:
    request = _request()
    client = _Client()
    context = TelegramDispatchContext(
        request.challenge_id, request.learning_group_id, -10055
    )
    published = asyncio.run(
        _provider(client).publish_poll(request, dispatch_context=context)
    )
    client.calls.clear()
    # No mapping is available here: closure is driven only by the durable reference.
    result = asyncio.run(
        _provider(client, None).close_poll(
            ClosePollRequest(
                challenge_id=request.challenge_id,
                poll_reference=published.poll_reference,
                idempotency_key="close-1",
            )
        )
    )
    assert result.closed is True
    assert client.calls == [("getMe",), ("stopPoll", -10055, 71, "poll-abc")]


def test_malformed_and_mismatched_references_fail_before_stop_poll() -> None:
    request = _request()
    client = _Client()
    provider = _provider(client)
    for reference, challenge_id, expected_code in (
        (
            "not-a-reference",
            request.challenge_id,
            MessagingErrorCode.UNKNOWN_POLL_REFERENCE,
        ),
        (
            "telegram-poll:v1:e30",
            request.challenge_id,
            MessagingErrorCode.UNKNOWN_POLL_REFERENCE,
        ),
        ("telegram-poll:v1:e30", uuid4(), MessagingErrorCode.UNKNOWN_POLL_REFERENCE),
    ):
        with pytest.raises(MessagingProviderError) as caught:
            asyncio.run(
                provider.close_poll(
                    ClosePollRequest(
                        challenge_id=challenge_id,
                        poll_reference=reference,
                        idempotency_key="close",
                    )
                )
            )
        assert caught.value.code is expected_code
    payload = {
        "bot_id": 1,
        "chat_id": -10,
        "challenge_id": str(request.challenge_id),
        "message_id": 1,
        "poll_id": "poll",
    }
    encoded = (
        base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    )
    reference = f"telegram-poll:v1:{encoded}"
    with pytest.raises(MessagingProviderError) as caught:
        asyncio.run(
            provider.close_poll(
                ClosePollRequest(
                    challenge_id=request.challenge_id,
                    poll_reference=reference,
                    idempotency_key="close",
                )
            )
        )
    assert caught.value.code is MessagingErrorCode.CONFIGURATION_ERROR
    assert not any(call[0] == "stopPoll" for call in client.calls)

    payload["bot_id"] = 12345
    encoded = (
        base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    )
    calls_before_challenge_mismatch = len(client.calls)
    with pytest.raises(MessagingProviderError) as caught:
        asyncio.run(
            provider.close_poll(
                ClosePollRequest(
                    challenge_id=uuid4(),
                    poll_reference=f"telegram-poll:v1:{encoded}",
                    idempotency_key="close-mismatch",
                )
            )
        )
    assert caught.value.code is MessagingErrorCode.POLL_CHALLENGE_MISMATCH
    assert len(client.calls) == calls_before_challenge_mismatch


@pytest.mark.parametrize("challenge_id", [12, [], {}, None])
def test_non_string_reference_challenge_ids_are_sanitized(
    challenge_id: object,
) -> None:
    request = _request()
    payload = {
        "bot_id": 12345,
        "chat_id": -10055,
        "challenge_id": challenge_id,
        "message_id": 71,
        "poll_id": "poll-abc",
    }
    encoded = (
        base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    )
    with pytest.raises(MessagingProviderError) as caught:
        asyncio.run(
            _provider(_Client()).close_poll(
                ClosePollRequest(
                    challenge_id=request.challenge_id,
                    poll_reference=f"telegram-poll:v1:{encoded}",
                    idempotency_key="close-malformed-reference",
                )
            )
        )
    assert caught.value.code is MessagingErrorCode.UNKNOWN_POLL_REFERENCE


@pytest.mark.parametrize(
    "message_id,poll_id",
    [(2**63, "poll-abc"), (71, "p" * 257)],
)
def test_unrepresentable_telegram_poll_identifiers_are_ambiguous(
    message_id: int, poll_id: str
) -> None:
    request = _request()
    client = _Client()
    client.poll = TelegramPollSent(-10055, message_id, poll_id)
    context = TelegramDispatchContext(
        request.challenge_id, request.learning_group_id, -10055
    )

    with pytest.raises(MessagingProviderError) as caught:
        asyncio.run(_provider(client).publish_poll(request, dispatch_context=context))

    assert caught.value.code is MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
    assert any(call[0] == "sendPoll" for call in client.calls)


def test_private_message_requires_captured_context() -> None:
    client = _Client()
    provider = _provider(
        client, SimpleNamespace(registration_status="active", telegram_chat_id=-10055)
    )
    challenge_id, group_id = uuid4(), uuid4()
    result = asyncio.run(
        provider.send_group_message(
            GroupMessageRequest(
                challenge_id=challenge_id,
                learning_group_id=group_id,
                text="Hello",
                idempotency_key="message-1",
            )
        )
    )
    assert result.message_reference == "telegram-message:v1:-10055:72"
    call_count = len(client.calls)
    with pytest.raises(MessagingProviderError) as caught:
        asyncio.run(
            provider.send_private_message(
                PrivateMessageRequest(
                    challenge_id=challenge_id,
                    student_id=uuid4(),
                    text="Hello",
                    idempotency_key="private-1",
                )
            )
        )
    assert caught.value.code is MessagingErrorCode.CONFIGURATION_ERROR
    assert len(client.calls) == call_count + 1
    result = asyncio.run(
        provider.send_private_message(
            PrivateMessageRequest(
                challenge_id=challenge_id,
                student_id=uuid4(),
                text="Your explanation is ready.",
                idempotency_key="private-2",
            ),
            dispatch_context=PrivateMessageDispatchContext(
                provider="telegram",
                provider_account_id=str(client.bot_id),
                recipient_id="7000000001",
            ),
        )
    )
    assert result.message_reference == "telegram-message:v1:7000000001:72"
    assert client.calls[-3:] == [
        ("configured",),
        ("getMe",),
        ("sendMessage", 7_000_000_001, "Your explanation is ready."),
    ]
    client.bot_id += 1
    with pytest.raises(MessagingProviderError) as wrong_bot:
        asyncio.run(
            provider.send_private_message(
                PrivateMessageRequest(
                    challenge_id=challenge_id,
                    student_id=uuid4(),
                    text="Do not reroute.",
                    idempotency_key="private-3",
                ),
                dispatch_context=PrivateMessageDispatchContext(
                    provider="telegram",
                    provider_account_id=str(client.bot_id - 1),
                    recipient_id="7000000001",
                ),
            )
        )
    assert wrong_bot.value.code is MessagingErrorCode.CONFIGURATION_ERROR
    assert client.calls[-1] == ("getMe",)


def test_group_message_context_verifies_captured_bot_before_sending() -> None:
    client = _Client()
    provider = _provider(client)
    request = GroupMessageRequest(
        challenge_id=uuid4(),
        learning_group_id=uuid4(),
        text="Approved explanation.",
        idempotency_key="final-group-explanation:test",
    )
    context = TelegramDispatchContext(
        request.challenge_id, request.learning_group_id, -10055, client.bot_id
    )

    result = asyncio.run(provider.send_group_message(request, dispatch_context=context))

    assert result.message_reference == "telegram-message:v1:-10055:72"
    assert client.calls == [
        ("configured",),
        ("getMe",),
        ("sendMessage", -10055, "Approved explanation."),
    ]

    client.calls.clear()
    client.bot_id += 1
    with pytest.raises(MessagingProviderError) as caught:
        asyncio.run(provider.send_group_message(request, dispatch_context=context))
    assert caught.value.code is MessagingErrorCode.CONFIGURATION_ERROR
    assert client.calls == [("configured",), ("getMe",)]
