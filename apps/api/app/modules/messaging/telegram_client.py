"""Minimal, explicitly invoked Telegram Bot API connectivity transport."""

import json
import math
import re
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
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
    """Minimum sanitized result returned by the explicit getMe check."""

    bot_id: int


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
        if type(bot_id) is not int or bot_id <= 0 or result.get("is_bot") is not True:
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        return TelegramConnectivityResult(bot_id=bot_id)

    def get_chat(self, chat_id: int) -> dict[str, object]:
        """Fetch and return a strictly object-shaped Telegram chat result."""
        return self._result_object("getChat", {"chat_id": chat_id})

    def get_chat_member(self, chat_id: int, user_id: int) -> dict[str, object]:
        """Fetch one member using the verified bot identity."""
        return self._result_object(
            "getChatMember", {"chat_id": chat_id, "user_id": user_id}
        )

    def _request(self, method: str, body: Mapping[str, object]) -> object | None:
        if method not in {"getMe", "getChat", "getChatMember"}:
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
            raise MessagingProviderError(MessagingErrorCode.TEMPORARY_FAILURE) from None
        except Exception:
            # Transport exceptions may include the token-bearing request URL.
            raise MessagingProviderError(MessagingErrorCode.TEMPORARY_FAILURE) from None

        payload = self._decode_response(response)
        if response.status_code == 401:
            raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
        if response.status_code == 403:
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        if response.status_code == 429:
            raise self._rate_limited_error(payload)
        if response.status_code == 408 or response.status_code >= 500:
            raise MessagingProviderError(MessagingErrorCode.TEMPORARY_FAILURE)
        if not 200 <= response.status_code < 300:
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)

        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise self._api_failure(payload)
        return payload

    def _result_object(
        self, method: str, body: Mapping[str, object]
    ) -> dict[str, object]:
        payload = self._request(method, body)
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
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
