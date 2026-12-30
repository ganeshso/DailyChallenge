"""Telegram adapter for the provider-neutral messaging contracts."""

import asyncio
import base64
import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.messaging.contracts import (
    ClosePollRequest,
    ClosePollResult,
    GroupMessageRequest,
    MessageResult,
    PrivateMessageDispatchContext,
    PrivateMessageRequest,
    PublishPollRequest,
    PublishPollResult,
)
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError
from app.modules.messaging.telegram_client import TelegramBotClient
from app.modules.telegram_groups.repository import get_mapping

_REFERENCE_PREFIX = "telegram-poll:v1:"
_REFERENCE_KEYS = {"bot_id", "chat_id", "challenge_id", "message_id", "poll_id"}
_INTEGER_LIMITS = (-(2**63), 2**63 - 1)


@dataclass(frozen=True)
class TelegramDispatchContext:
    """Call-scoped destination captured under DC-62's group-first locks."""

    challenge_id: UUID
    learning_group_id: UUID
    chat_id: int
    bot_id: int | None = None


@dataclass(frozen=True)
class _PollReference:
    bot_id: int
    chat_id: int
    challenge_id: UUID
    message_id: int
    poll_id: str


class TelegramMessagingProvider:
    """Send polls and messages using an approved Telegram destination."""

    requires_locked_publication_dispatch = True

    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        client: TelegramBotClient | None = None,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._client = client or TelegramBotClient(settings)

    def ensure_dispatch_configuration(self) -> None:
        """Validate local Telegram opt-in and credentials without network I/O."""
        self._client.ensure_configured()

    async def publish_poll(
        self,
        request: PublishPollRequest,
        *,
        dispatch_context: TelegramDispatchContext | None = None,
    ) -> PublishPollResult:
        await asyncio.to_thread(self._client.ensure_configured)
        chat_id = await asyncio.to_thread(
            self._destination,
            request.learning_group_id,
            request.challenge_id,
            dispatch_context,
        )
        if len(request.question_text) > 300 or not 2 <= len(request.options) <= 12:
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        if any(
            not option.text.strip() or len(option.text) > 100
            for option in request.options
        ):
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        bot = await asyncio.to_thread(self._client.verify_connectivity)
        sent = await asyncio.to_thread(
            self._client.send_poll,
            chat_id,
            request.question_text,
            tuple(option.text for option in request.options),
            request.closes_at,
        )
        reference = _encode_reference(
            _PollReference(
                bot.bot_id, chat_id, request.challenge_id, sent.message_id, sent.poll_id
            )
        )
        try:
            _decode_reference(reference)
        except MessagingProviderError:
            # Telegram may have created the poll, but the reference cannot be
            # stored and later used safely. The outcome must be reconciled.
            raise MessagingProviderError(
                MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
            ) from None
        option_id_map = (
            {
                persistent_id: option.option_id
                for persistent_id, option in zip(
                    sent.option_persistent_ids, request.options, strict=True
                )
            }
            if sent.option_persistent_ids
            else {}
        )
        return PublishPollResult(
            poll_reference=reference,
            provider="telegram",
            provider_account_id=str(bot.bot_id),
            provider_poll_id=sent.poll_id,
            provider_chat_id=str(sent.chat_id),
            provider_message_id=str(sent.message_id),
            option_id_order=tuple(option.option_id for option in request.options),
            provider_option_id_map=option_id_map,
        )

    async def close_poll(self, request: ClosePollRequest) -> ClosePollResult:
        reference = validate_poll_reference(
            request.poll_reference, request.challenge_id
        )
        bot = await asyncio.to_thread(self._client.verify_connectivity)
        if bot.bot_id != reference.bot_id:
            raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
        await asyncio.to_thread(
            self._client.stop_poll,
            reference.chat_id,
            reference.message_id,
            reference.poll_id,
        )
        return ClosePollResult(poll_reference=request.poll_reference)

    async def send_group_message(
        self,
        request: GroupMessageRequest,
        *,
        dispatch_context: TelegramDispatchContext | None = None,
    ) -> MessageResult:
        await asyncio.to_thread(self._client.ensure_configured)
        chat_id = await asyncio.to_thread(
            self._destination,
            request.learning_group_id,
            request.challenge_id,
            dispatch_context,
        )
        if dispatch_context is not None and dispatch_context.bot_id is not None:
            bot = await asyncio.to_thread(self._client.verify_connectivity)
            if bot.bot_id != dispatch_context.bot_id:
                raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
        if len(request.text) > 4096:
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        sent = await asyncio.to_thread(self._client.send_message, chat_id, request.text)
        return MessageResult(
            message_reference=f"telegram-message:v1:{sent.chat_id}:{sent.message_id}"
        )

    async def send_private_message(
        self,
        request: PrivateMessageRequest,
        *,
        dispatch_context: PrivateMessageDispatchContext | None = None,
    ) -> MessageResult:
        await asyncio.to_thread(self._client.ensure_configured)
        if (
            dispatch_context is None
            or dispatch_context.provider != "telegram"
            or not dispatch_context.provider_account_id.isascii()
            or not dispatch_context.provider_account_id.isdecimal()
            or dispatch_context.provider_account_id.startswith("0")
        ):
            raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
        try:
            recipient_id = int(dispatch_context.recipient_id)
        except ValueError:
            raise MessagingProviderError(
                MessagingErrorCode.CONFIGURATION_ERROR
            ) from None
        if (
            not dispatch_context.recipient_id.isascii()
            or not dispatch_context.recipient_id.isdecimal()
            or dispatch_context.recipient_id.startswith("0")
            or not 0 < recipient_id <= 2**63 - 1
            or len(request.text) > 4096
        ):
            raise MessagingProviderError(MessagingErrorCode.PERMANENT_FAILURE)
        bot = await asyncio.to_thread(self._client.verify_connectivity)
        if str(bot.bot_id) != dispatch_context.provider_account_id:
            raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
        sent = await asyncio.to_thread(
            self._client.send_message, recipient_id, request.text
        )
        return MessageResult(
            message_reference=f"telegram-message:v1:{sent.chat_id}:{sent.message_id}"
        )

    def _destination(
        self,
        group_id: UUID,
        challenge_id: UUID,
        context: TelegramDispatchContext | None,
    ) -> int:
        if context is not None:
            if (
                context.challenge_id != challenge_id
                or context.learning_group_id != group_id
            ):
                raise MessagingProviderError(MessagingErrorCode.INVALID_OUTBOX_PAYLOAD)
            return _validate_chat_id(context.chat_id)
        with self._session_factory() as session:
            mapping = get_mapping(session, group_id)
            if mapping is None or mapping.registration_status != "active":
                raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
            chat_id = mapping.telegram_chat_id
        return _validate_chat_id(chat_id)


def _validate_chat_id(value: object) -> int:
    if (
        type(value) is not int
        or not _INTEGER_LIMITS[0] <= value <= _INTEGER_LIMITS[1]
        or value == 0
    ):
        raise MessagingProviderError(MessagingErrorCode.CONFIGURATION_ERROR)
    return value


def _encode_reference(reference: _PollReference) -> str:
    payload = {
        "bot_id": reference.bot_id,
        "chat_id": reference.chat_id,
        "challenge_id": str(reference.challenge_id),
        "message_id": reference.message_id,
        "poll_id": reference.poll_id,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    encoded = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return f"{_REFERENCE_PREFIX}{encoded}"


def _decode_reference(value: str) -> _PollReference:
    try:
        if len(value) > 2048:
            raise ValueError
        if not value.startswith(_REFERENCE_PREFIX):
            raise ValueError
        encoded = value[len(_REFERENCE_PREFIX) :]
        if not encoded or not re.fullmatch(r"[A-Za-z0-9_-]+", encoded):
            raise ValueError
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        payload: Any = json.loads(raw)
        if not isinstance(payload, dict) or set(payload) != _REFERENCE_KEYS:
            raise ValueError
        bot_id = payload["bot_id"]
        message_id = payload["message_id"]
        poll_id = payload["poll_id"]
        if type(bot_id) is not int or not 0 < bot_id <= 2**63 - 1:
            raise ValueError
        if type(message_id) is not int or not 0 < message_id <= 2**63 - 1:
            raise ValueError
        if not isinstance(poll_id, str) or not poll_id.strip() or len(poll_id) > 256:
            raise ValueError
        chat_id = payload["chat_id"]
        if (
            type(chat_id) is not int
            or chat_id == 0
            or not _INTEGER_LIMITS[0] <= chat_id <= _INTEGER_LIMITS[1]
        ):
            raise ValueError
        challenge_id = payload["challenge_id"]
        if not isinstance(challenge_id, str):
            raise ValueError
        return _PollReference(bot_id, chat_id, UUID(challenge_id), message_id, poll_id)
    except (ValueError, TypeError, KeyError, RecursionError, json.JSONDecodeError):
        raise MessagingProviderError(
            MessagingErrorCode.UNKNOWN_POLL_REFERENCE
        ) from None


def validate_poll_reference(value: object, challenge_id: UUID) -> _PollReference:
    """Decode a Telegram reference and verify its challenge association."""
    if not isinstance(value, str):
        raise MessagingProviderError(MessagingErrorCode.UNKNOWN_POLL_REFERENCE)
    reference = _decode_reference(value)
    if reference.challenge_id != challenge_id:
        raise MessagingProviderError(MessagingErrorCode.POLL_CHALLENGE_MISMATCH)
    return reference
