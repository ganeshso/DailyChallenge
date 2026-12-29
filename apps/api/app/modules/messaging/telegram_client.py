"""Minimal, explicitly invoked Telegram Bot API connectivity transport."""

import json
import math
import re
import ssl
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPResponse
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    Request,
    build_opener,
)

from pydantic import SecretStr

from app.core.config import Settings
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError

_API_URL = "https://api.telegram.org/bot{token}/{method}"
_TOKEN_PATTERN = re.compile(r"[1-9][0-9]{0,19}:[A-Za-z0-9_-]{20,128}\Z")
_MAX_RESPONSE_BYTES = 64 * 1024


@dataclass(frozen=True)
class TelegramConnectivityResult:
    """Verified bot identifiers returned by the explicit getMe check."""

    bot_id: int
    username: str


@dataclass(frozen=True)
class TelegramPollSent:
    chat_id: int
    message_id: int
    poll_id: str
    option_persistent_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class TelegramMessageSent:
    chat_id: int
    message_id: int


@dataclass(frozen=True)
class TelegramHttpResponse:
    """Bounded response value after the underlying HTTP resource is closed."""

    status_code: int
    headers: Mapping[str, str]
    body: bytes


class TelegramTransport(Protocol):
    """Injectable JSON POST transport used by connectivity verification."""

    def post_json(
        self,
        url: str,
        *,
        timeout_seconds: int,
        follow_redirects: bool,
        json_body: Mapping[str, object] | None = None,
    ) -> TelegramHttpResponse: ...


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class _UrllibTelegramTransport:
    """Stdlib HTTPS transport with certificate checks and redirects disabled."""

    def __init__(self) -> None:
        self._opener = build_opener(
            _NoRedirectHandler(), HTTPSHandler(context=ssl.create_default_context())
        )

    def post_json(
        self,
        url: str,
        *,
        timeout_seconds: int,
        follow_redirects: bool,
        json_body: Mapping[str, object] | None = None,
    ) -> TelegramHttpResponse:
        if follow_redirects:
            raise ValueError("Telegram transport redirects must remain disabled.")
        request = Request(
            url,
            data=json.dumps(dict(json_body or {}), separators=(",", ":")).encode(),
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            response: HTTPResponse = self._opener.open(request, timeout=timeout_seconds)
        except HTTPError as error:
            response = error
        try:
            body = response.read(_MAX_RESPONSE_BYTES + 1)
            return TelegramHttpResponse(
                status_code=getattr(response, "status", response.code),
                headers=dict(response.headers.items()),
                body=body,
            )
        finally:
            response.close()


class TelegramBotClient:
    """Minimal official Bot API client used for connectivity and registration."""

    def __init__(
        self, settings: Settings, transport: TelegramTransport | None = None
    ) -> None:
        self._settings = settings
        self._transport = transport or _UrllibTelegramTransport()

    def verify_connectivity(self) -> TelegramConnectivityResult:
        """Call getMe after validating opt-in and token safety locally."""
        payload = self._request("getMe", {})
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        bot_id = result.get("id")
        if (
            type(bot_id) is not int
            or not 0 < bot_id <= 2**63 - 1
            or result.get("is_bot") is not True
        ):
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        username = result.get("username")
        if not isinstance(username, str) or not re.fullmatch(
            r"[A-Za-z0-9_]{5,32}", username
        ):
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        return TelegramConnectivityResult(bot_id=bot_id, username=username)

    def ensure_configured(self) -> None:
        """Reject disabled or malformed local configuration before database I/O."""
        self._validated_token()

    def get_chat(self, chat_id: int) -> dict[str, object]:
        """Fetch and return a strictly object-shaped Telegram chat result."""
        return self._result_object("getChat", {"chat_id": chat_id})

    def get_chat_member(self, chat_id: int, user_id: int) -> dict[str, object]:
        """Fetch one member using the verified bot identity."""
        return self._result_object(
            "getChatMember", {"chat_id": chat_id, "user_id": user_id}
        )

    def send_poll(
        self,
        chat_id: int,
        question: str,
        options: tuple[str, ...],
        closes_at: datetime | None = None,
    ) -> TelegramPollSent:
        parameters: dict[str, object] = {
            "chat_id": chat_id,
            "question": question,
            "options": [{"text": option} for option in options],
            "is_anonymous": False,
            "type": "regular",
            "allows_multiple_answers": False,
            "allows_revoting": True,
            "shuffle_options": False,
            "allow_adding_options": False,
        }
        if closes_at is not None:
            close_timestamp = int(closes_at.timestamp())
            if close_timestamp - time.time() < 5:
                raise MessagingProviderError(MessagingErrorCode.STALE_PUBLICATION)
            parameters["close_date"] = close_timestamp
        result = self._result_object(
            "sendPoll",
            parameters,
            ambiguous=True,
        )
        chat = result.get("chat")
        poll = result.get("poll")
        message_id = result.get("message_id")
        poll_id = poll.get("id") if isinstance(poll, dict) else None
        poll_options = poll.get("options") if isinstance(poll, dict) else None
        result_chat_id = chat.get("id") if isinstance(chat, dict) else None
        if (
            type(message_id) is not int
            or message_id <= 0
            or message_id > 2**63 - 1
            or type(result_chat_id) is not int
            or result_chat_id != chat_id
            or not isinstance(poll_id, str)
            or not poll_id.strip()
            or len(poll_id) > 256
        ):
            raise MessagingProviderError(MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME)
        values = (
            [
                item.get("persistent_id") if isinstance(item, dict) else None
                for item in poll_options
            ]
            if isinstance(poll_options, list)
            else []
        )
        if (
            len(values) != len(options)
            or any(
                not isinstance(value, str) or not value.strip() or len(value) > 128
                for value in values
            )
            or len(set(values)) != len(values)
        ):
            raise MessagingProviderError(MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME)
        persistent_ids = tuple(values)
        return TelegramPollSent(chat_id, message_id, poll_id, persistent_ids)

    def stop_poll(
        self, chat_id: int, message_id: int, expected_poll_id: str
    ) -> dict[str, object]:
        result = self._result_object(
            "stopPoll",
            {"chat_id": chat_id, "message_id": message_id},
            ambiguous=True,
        )
        if result.get("id") != expected_poll_id or result.get("is_closed") is not True:
            raise MessagingProviderError(MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME)
        return result

    def send_message(self, chat_id: int, text: str) -> TelegramMessageSent:
        result = self._result_object(
            "sendMessage", {"chat_id": chat_id, "text": text}, ambiguous=True
        )
        chat = result.get("chat")
        result_chat_id = chat.get("id") if isinstance(chat, dict) else None
        message_id = result.get("message_id")
        if (
            type(message_id) is not int
            or message_id <= 0
            or message_id > 2**63 - 1
            or type(result_chat_id) is not int
            or result_chat_id != chat_id
        ):
            raise MessagingProviderError(MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME)
        return TelegramMessageSent(chat_id, message_id)

    def _request(
        self, method: str, body: Mapping[str, object], *, ambiguous: bool = False
    ) -> object | None:
        if method not in {
            "getMe",
            "getChat",
            "getChatMember",
            "sendPoll",
            "stopPoll",
            "sendMessage",
        }:
            raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
        token = self._validated_token()
        try:
            response = self._transport.post_json(
                _API_URL.format(token=token, method=method),
                timeout_seconds=self._settings.telegram_timeout_seconds,
                follow_redirects=False,
                json_body=body,
            )
        except (TimeoutError, URLError, OSError, ValueError):
            code = (
                MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
                if ambiguous
                else MessagingErrorCode.TEMPORARY_FAILURE
            )
            raise MessagingProviderError(code) from None
        except Exception:
            # Transport exceptions may include the token-bearing request URL.
            code = (
                MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
                if ambiguous
                else MessagingErrorCode.TEMPORARY_FAILURE
            )
            raise MessagingProviderError(code) from None

        payload = self._decode_response(response)
        if response.status_code == 401:
            raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
        if response.status_code == 403:
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        if response.status_code == 429:
            raise self._rate_limited_error(payload)
        if response.status_code == 408 or response.status_code >= 500:
            code = (
                MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
                if ambiguous
                else MessagingErrorCode.TEMPORARY_FAILURE
            )
            raise MessagingProviderError(code)
        if not 200 <= response.status_code < 300:
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)

        if not isinstance(payload, dict) or payload.get("ok") is not True:
            if (
                ambiguous
                and 200 <= response.status_code < 300
                and (not isinstance(payload, dict) or payload.get("ok") is not False)
            ):
                raise MessagingProviderError(
                    MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
                )
            error = self._api_failure(payload)
            if ambiguous and error.code is MessagingErrorCode.TEMPORARY_FAILURE:
                raise MessagingProviderError(
                    MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
                )
            raise error
        return payload

    def _result_object(
        self, method: str, body: Mapping[str, object], *, ambiguous: bool = False
    ) -> dict[str, object]:
        payload = self._request(method, body, ambiguous=ambiguous)
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            code = (
                MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
                if ambiguous
                else MessagingErrorCode.PERMANENT_FAILURE
            )
            raise MessagingProviderError(code)
        return result

    def _validated_token(self) -> str:
        token_value: SecretStr | None = self._settings.telegram_bot_token
        if not self._settings.telegram_enabled or token_value is None:
            raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
        token = token_value.get_secret_value()
        if not _TOKEN_PATTERN.fullmatch(token):
            raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
        return token

    @staticmethod
    def _decode_response(response: TelegramHttpResponse) -> object | None:
        if len(response.body) > _MAX_RESPONSE_BYTES:
            return None
        try:
            return json.loads(response.body)
        except (ValueError, RecursionError, TypeError):
            return None

    @staticmethod
    def _api_failure(payload: object | None) -> MessagingProviderError:
        if not isinstance(payload, dict) or payload.get("ok") is not False:
            return MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        error_code = payload.get("error_code")
        if error_code == 401:
            return MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
        if error_code == 429:
            return TelegramBotClient._rate_limited_error(payload)
        if isinstance(error_code, int) and error_code >= 500:
            return MessagingProviderError(MessagingErrorCode.TEMPORARY_FAILURE)
        return MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)

    @staticmethod
    def _rate_limited_error(payload: object | None) -> MessagingProviderError:
        retry_after: float | None = None
        if isinstance(payload, dict):
            parameters = payload.get("parameters")
            if isinstance(parameters, dict):
                value = parameters.get("retry_after")
                if type(value) in (int, float) and value >= 0:
                    try:
                        seconds = float(value)
                    except OverflowError:
                        seconds = math.inf
                    if math.isfinite(seconds):
                        retry_after = seconds
        return MessagingProviderError(
            MessagingErrorCode.RATE_LIMITED,
            retry_after_seconds=retry_after,
        )


def verify_telegram_connectivity(
    settings: Settings, transport: TelegramTransport | None = None
) -> TelegramConnectivityResult:
    """Convenience entry point for the local operator command and tests."""
    return TelegramBotClient(settings, transport).verify_connectivity()
