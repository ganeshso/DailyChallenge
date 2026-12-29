"""Database-free tests for secure Telegram bot connectivity."""

import json
import ssl
import traceback
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError
from app.modules.messaging.telegram_check import main
from app.modules.messaging.telegram_client import (
    TelegramBotClient,
    TelegramHttpResponse,
    _NoRedirectHandler,
    _UrllibTelegramTransport,
)

TOKEN = "123456789:abcdefghijklmnopqrstuvwxyzABCDEFGH"
API_URL = f"https://api.telegram.org/bot{TOKEN}/getMe"
BOT_BODY = json.dumps(
    {
        "ok": True,
        "result": {
            "id": 123456789,
            "is_bot": True,
            "username": "daily_challenge_test_bot",
        },
    }
).encode()


class FakeTransport:
    def __init__(
        self,
        response: TelegramHttpResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response or TelegramHttpResponse(200, {}, BOT_BODY)
        self.error = error
        self.calls: list[tuple[str, int, bool]] = []
        self.bodies: list[Mapping[str, object] | None] = []

    def post_json(
        self,
        url: str,
        *,
        timeout_seconds: int,
        follow_redirects: bool,
        json_body: Mapping[str, object] | None = None,
    ) -> TelegramHttpResponse:
        self.calls.append((url, timeout_seconds, follow_redirects))
        self.bodies.append(json_body)
        if self.error is not None:
            raise self.error
        return self.response


def settings(**overrides: Any) -> Settings:
    values: dict[str, object] = {
        "telegram_enabled": True,
        "telegram_bot_token": TOKEN,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def response(status: int, body: object) -> TelegramHttpResponse:
    return TelegramHttpResponse(status, {}, json.dumps(body).encode())


def test_telegram_settings_are_disabled_with_optional_token_and_default_timeout() -> (
    None
):
    configured = Settings(_env_file=None)

    assert configured.telegram_enabled is False
    assert configured.telegram_bot_token is None
    assert configured.telegram_timeout_seconds == 10


def test_telegram_settings_use_existing_environment_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DAILY_CHALLENGE_TELEGRAM_ENABLED", "true")
    monkeypatch.setenv("DAILY_CHALLENGE_TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("DAILY_CHALLENGE_TELEGRAM_TIMEOUT_SECONDS", "30")

    configured = Settings(_env_file=None)

    assert configured.telegram_enabled is True
    assert configured.telegram_bot_token is not None
    assert configured.telegram_bot_token.get_secret_value() == TOKEN
    assert configured.telegram_timeout_seconds == 30


@pytest.mark.parametrize("timeout", [1, 10, 30])
def test_telegram_timeout_accepts_bounded_values(timeout: int) -> None:
    assert (
        settings(telegram_timeout_seconds=timeout).telegram_timeout_seconds == timeout
    )


@pytest.mark.parametrize("timeout", [0, 31, -1])
def test_telegram_timeout_rejects_out_of_range_values(timeout: int) -> None:
    with pytest.raises(ValidationError):
        settings(telegram_timeout_seconds=timeout)


def test_secret_token_is_masked_by_settings_repr() -> None:
    configured = settings()

    assert isinstance(configured.telegram_bot_token, SecretStr)
    assert TOKEN not in repr(configured)
    assert "**********" in repr(configured.telegram_bot_token)


@pytest.mark.parametrize(
    "enabled,token",
    [
        (False, TOKEN),
        (True, None),
        (True, ""),
        (True, "   "),
        (True, "not-a-token"),
        (True, "0:abcdefghijklmnopqrstuvwxyzABCDEFGH"),
        (True, "123456789:invalid/token-credential-value"),
        (True, "123456789:invalid?query-credential-value"),
        (True, "123456789:contains whitespace credential"),
    ],
)
def test_invalid_configuration_fails_before_transport_call(
    enabled: bool, token: str | None
) -> None:
    transport = FakeTransport()
    client = TelegramBotClient(
        settings(telegram_enabled=enabled, telegram_bot_token=token), transport
    )

    with pytest.raises(MessagingProviderError) as caught:
        client.verify_connectivity()

    assert caught.value.code is MessagingErrorCode.CONFIGURATION_ERROR
    assert transport.calls == []


def test_successful_get_me_returns_only_numeric_bot_identity() -> None:
    transport = FakeTransport()

    result = TelegramBotClient(settings(), transport).verify_connectivity()

    assert result.bot_id == 123456789
    assert result.username == "daily_challenge_test_bot"
    assert transport.calls == [(API_URL, 10, False)]


@pytest.mark.parametrize(
    "http_response,code",
    [
        (
            TelegramHttpResponse(401, {}, b'{"ok":false}'),
            MessagingErrorCode.CONFIGURATION_ERROR,
        ),
        (
            TelegramHttpResponse(403, {}, b'{"ok":false}'),
            MessagingErrorCode.PERMANENT_FAILURE,
        ),
        (
            response(429, {"ok": False, "parameters": {"retry_after": 17}}),
            MessagingErrorCode.RATE_LIMITED,
        ),
        (TelegramHttpResponse(408, {}, b"{}"), MessagingErrorCode.TEMPORARY_FAILURE),
        (TelegramHttpResponse(500, {}, b"{}"), MessagingErrorCode.TEMPORARY_FAILURE),
        (
            TelegramHttpResponse(302, {"Location": "https://elsewhere.invalid"}, b""),
            MessagingErrorCode.PERMANENT_FAILURE,
        ),
    ],
)
def test_http_failures_are_mapped_to_sanitized_errors(
    http_response: TelegramHttpResponse, code: MessagingErrorCode
) -> None:
    client = TelegramBotClient(settings(), FakeTransport(http_response))

    with pytest.raises(MessagingProviderError) as caught:
        client.verify_connectivity()

    assert caught.value.code is code
    assert TOKEN not in str(caught.value)
    if code is MessagingErrorCode.RATE_LIMITED:
        assert caught.value.retry_after_seconds == 17


@pytest.mark.parametrize(
    "error", [TimeoutError(TOKEN), OSError(TOKEN), RuntimeError(TOKEN)]
)
def test_transport_exceptions_never_escape_with_secret(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    transport = FakeTransport(error=error)
    client = TelegramBotClient(settings(), transport)

    with pytest.raises(MessagingProviderError) as caught:
        client.verify_connectivity()

    rendered = "".join(traceback.format_exception(caught.value))
    assert TOKEN not in str(caught.value)
    assert TOKEN not in rendered
    assert TOKEN not in caplog.text
    assert caught.value.code is MessagingErrorCode.TEMPORARY_FAILURE
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "body",
    [
        b"not-json",
        b"[]",
        b'{"ok":true}',
        b'{"ok":true,"result":null}',
        b'{"ok":true,"result":{"id":0,"is_bot":true}}',
        b'{"ok":true,"result":{"id":true,"is_bot":true}}',
        b'{"ok":true,"result":{"id":123,"is_bot":false}}',
    ],
)
def test_malformed_success_responses_and_non_bot_identity_are_rejected(
    body: bytes,
) -> None:
    client = TelegramBotClient(
        settings(), FakeTransport(TelegramHttpResponse(200, {}, body))
    )

    with pytest.raises(MessagingProviderError) as caught:
        client.verify_connectivity()

    assert caught.value.code is MessagingErrorCode.PERMANENT_FAILURE


def test_oversized_response_is_rejected() -> None:
    client = TelegramBotClient(
        settings(),
        FakeTransport(TelegramHttpResponse(200, {}, b" " * (64 * 1024 + 1))),
    )

    with pytest.raises(MessagingProviderError) as caught:
        client.verify_connectivity()

    assert caught.value.code is MessagingErrorCode.PERMANENT_FAILURE


@pytest.mark.parametrize(
    "body",
    [
        b'{"ok":true,"result":{"id":' + b"9" * 5000 + b',"is_bot":true}}',
        b"[" * 2000 + b"0" + b"]" * 2000,
    ],
    ids=["large-integer-literal", "deeply-nested-json"],
)
def test_decoder_limit_failures_return_sanitized_provider_errors(body: bytes) -> None:
    client = TelegramBotClient(
        settings(), FakeTransport(TelegramHttpResponse(200, {}, body))
    )

    with pytest.raises(MessagingProviderError) as caught:
        client.verify_connectivity()

    assert caught.value.code is MessagingErrorCode.PERMANENT_FAILURE
    assert str(caught.value) == "Messaging delivery cannot be completed."


class _FakeResponse:
    status = 200
    code = 200
    headers: Mapping[str, str] = {"Content-Type": "application/json"}

    def __init__(self) -> None:
        self.closed = False

    def read(self, size: int) -> bytes:
        assert size == 64 * 1024 + 1
        return BOT_BODY

    def close(self) -> None:
        self.closed = True


class _FakeOpener:
    def __init__(self, response_value: _FakeResponse) -> None:
        self.response_value = response_value
        self.call: tuple[object, float] | None = None

    def open(self, request: object, timeout: float) -> _FakeResponse:
        self.call = (request, timeout)
        return self.response_value


def test_stdlib_transport_posts_json_with_timeout_and_closes_response() -> None:
    transport = _UrllibTelegramTransport()
    fake_response = _FakeResponse()
    opener = _FakeOpener(fake_response)
    transport._opener = opener  # type: ignore[assignment]

    result = transport.post_json(API_URL, timeout_seconds=10, follow_redirects=False)

    request, timeout = opener.call or (None, 0)
    assert request is not None
    assert getattr(request, "full_url") == API_URL
    assert getattr(request, "method") == "POST"
    assert getattr(request, "data") == b"{}"
    assert getattr(request, "get_header")("Content-type") == "application/json"
    assert timeout == 10
    assert result.status_code == 200
    assert fake_response.closed is True


def test_redirect_handler_never_constructs_a_redirect_request() -> None:
    handler = _NoRedirectHandler()

    assert (
        handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere")
        is None
    )


def test_default_transport_uses_certificate_verification() -> None:
    transport = _UrllibTelegramTransport()
    https_handler = next(
        handler
        for handler in transport._opener.handlers
        if handler.__class__.__name__ == "HTTPSHandler"
    )

    assert https_handler._context.verify_mode == ssl.CERT_REQUIRED
    assert https_handler._context.check_hostname is True


def test_operator_command_prints_only_sanitized_success(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "app.modules.messaging.telegram_check.get_settings", lambda: settings()
    )
    monkeypatch.setattr(
        "app.modules.messaging.telegram_check.verify_telegram_connectivity",
        lambda configured: type(
            "Result",
            (),
            {"bot_id": 123456789, "username": "daily_challenge_test_bot"},
        )(),
    )

    assert main([]) == 0
    assert (
        capsys.readouterr().out == "Telegram connectivity verified (bot id: 123456789, "
        "username: daily_challenge_test_bot).\n"
    )


def test_operator_command_prints_controlled_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(configured: Settings) -> None:
        raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)

    monkeypatch.setattr(
        "app.modules.messaging.telegram_check.get_settings", lambda: settings()
    )
    monkeypatch.setattr(
        "app.modules.messaging.telegram_check.verify_telegram_connectivity", fail
    )

    assert main([]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Telegram connectivity failed: configuration_error.\n"


def test_operator_command_rejects_arguments_without_echoing_them(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main([TOKEN]) == 2
    captured = capsys.readouterr()
    assert TOKEN not in captured.out
    assert TOKEN not in captured.err
    assert captured.err == "This command accepts no arguments.\n"


def test_registration_calls_send_only_minimal_json_bodies() -> None:
    class RecordingTransport(FakeTransport):
        def __init__(self) -> None:
            self.requests: list[tuple[str, Mapping[str, object]]] = []

        def post_json(
            self,
            url: str,
            *,
            timeout_seconds: int,
            follow_redirects: bool,
            json_body: Mapping[str, object] | None = None,
        ) -> TelegramHttpResponse:
            self.requests.append((url, json_body or {}))
            if url.endswith("/getMe"):
                return response(
                    200,
                    {
                        "ok": True,
                        "result": {
                            "id": 123456789,
                            "is_bot": True,
                            "username": "daily_challenge_test_bot",
                        },
                    },
                )
            if url.endswith("/getChat"):
                return response(
                    200, {"ok": True, "result": {"id": -123456789, "type": "group"}}
                )
            return response(
                200,
                {
                    "ok": True,
                    "result": {
                        "user": {"id": 123456789, "is_bot": True},
                        "status": "administrator",
                    },
                },
            )

    transport = RecordingTransport()
    client = TelegramBotClient(settings(), transport)

    assert client.verify_connectivity().bot_id == 123456789
    assert client.get_chat(-123456789)["id"] == -123456789
    assert client.get_chat_member(-123456789, 123456789)["status"] == "administrator"
    assert [body for _, body in transport.requests] == [
        {},
        {"chat_id": -123456789},
        {"chat_id": -123456789, "user_id": 123456789},
    ]


def test_poll_message_and_close_use_exact_minimal_regular_poll_fields() -> None:
    class MutationTransport(FakeTransport):
        def post_json(
            self,
            url: str,
            *,
            timeout_seconds: int,
            follow_redirects: bool,
            json_body: Mapping[str, object] | None = None,
        ) -> TelegramHttpResponse:
            self.calls.append((url, timeout_seconds, follow_redirects))
            self.bodies.append(json_body)
            if url.endswith("/sendPoll"):
                return response(
                    200,
                    {
                        "ok": True,
                        "result": {
                            "message_id": 71,
                            "chat": {"id": -10055},
                            "poll": {
                                "id": "poll-abc",
                                "options": [
                                    {"text": "First", "persistent_id": "stable-a"},
                                    {"text": "Second", "persistent_id": "stable-b"},
                                ],
                            },
                        },
                    },
                )
            if url.endswith("/stopPoll"):
                return response(
                    200,
                    {
                        "ok": True,
                        "result": {
                            "id": "poll-abc",
                            "is_closed": True,
                        },
                    },
                )
            return response(
                200,
                {
                    "ok": True,
                    "result": {
                        "message_id": 72,
                        "chat": {"id": -10055},
                    },
                },
            )

    transport = MutationTransport()
    client = TelegramBotClient(settings(), transport)
    closes_at = datetime.now(UTC) + timedelta(minutes=10)
    poll = client.send_poll(
        -10055, "Question?", ("First", "Second"), closes_at=closes_at
    )
    client.stop_poll(-10055, poll.message_id, poll.poll_id)
    message = client.send_message(-10055, "Group message")

    assert poll.poll_id == "poll-abc"
    assert message.message_id == 72
    assert transport.bodies == [
        {
            "chat_id": -10055,
            "question": "Question?",
            "options": [{"text": "First"}, {"text": "Second"}],
            "is_anonymous": False,
            "type": "regular",
            "allows_multiple_answers": False,
            "allows_revoting": True,
            "shuffle_options": False,
            "allow_adding_options": False,
            "close_date": int(closes_at.timestamp()),
        },
        {"chat_id": -10055, "message_id": 71},
        {"chat_id": -10055, "text": "Group message"},
    ]


def test_send_poll_rejects_deadline_inside_provider_minimum_window() -> None:
    transport = FakeTransport()
    client = TelegramBotClient(settings(), transport)
    with pytest.raises(MessagingProviderError) as error:
        client.send_poll(
            -10055,
            "Question?",
            ("First", "Second"),
            closes_at=datetime.now(UTC) + timedelta(seconds=4),
        )
    assert error.value.code is MessagingErrorCode.STALE_PUBLICATION
    assert transport.calls == []


def test_send_poll_returns_persistent_option_ids_in_display_order() -> None:
    class PersistentIdTransport(FakeTransport):
        def post_json(
            self,
            url: str,
            *,
            timeout_seconds: int,
            follow_redirects: bool,
            json_body: Mapping[str, object] | None = None,
        ) -> TelegramHttpResponse:
            self.calls.append((url, timeout_seconds, follow_redirects))
            self.bodies.append(json_body)
            return response(
                200,
                {
                    "ok": True,
                    "result": {
                        "message_id": 71,
                        "chat": {"id": -10055},
                        "poll": {
                            "id": "poll-abc",
                            "options": [
                                {"text": "First", "persistent_id": "stable-a"},
                                {"text": "Second", "persistent_id": "stable-b"},
                            ],
                        },
                    },
                },
            )

    poll = TelegramBotClient(settings(), PersistentIdTransport()).send_poll(
        -10055, "Question?", ("First", "Second")
    )

    assert poll.option_persistent_ids == ("stable-a", "stable-b")


@pytest.mark.parametrize(
    "error,expected",
    [
        (TimeoutError("private"), MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME),
        (OSError("private"), MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME),
    ],
)
def test_mutating_request_transport_failures_are_ambiguous(
    error: Exception, expected: MessagingErrorCode
) -> None:
    client = TelegramBotClient(settings(), FakeTransport(error=error))
    with pytest.raises(MessagingProviderError) as caught:
        client.send_message(-10055, "safe")
    assert caught.value.code is expected


def test_rate_limit_retry_delay_is_finite_and_nonnegative() -> None:
    client = TelegramBotClient(
        settings(),
        FakeTransport(response(429, {"ok": False, "parameters": {"retry_after": 8}})),
    )
    with pytest.raises(MessagingProviderError) as caught:
        client.send_message(-10055, "safe")
    assert caught.value.code is MessagingErrorCode.RATE_LIMITED
    assert caught.value.retry_after_seconds == 8


def test_malformed_success_after_mutation_is_unknown_outcome() -> None:
    client = TelegramBotClient(
        settings(), FakeTransport(TelegramHttpResponse(200, {}, b"not-json"))
    )
    with pytest.raises(MessagingProviderError) as caught:
        client.send_message(-10055, "safe")
    assert caught.value.code is MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
