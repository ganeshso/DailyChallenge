"""Secure Telegram webhook authentication and allowlisted normalization."""

import hashlib
import hmac
import json
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.config import Settings

MAX_WEBHOOK_BODY_BYTES = 16 * 1024
_MAX_RATE_LIMIT_BUCKETS = 10_000
_START_PAYLOAD = re.compile(r"/start ([A-Za-z0-9_-]{1,64})\Z")
_TELEGRAM_USER_ID_MAX = 2**63 - 1
_POLL_ID_MAX_LENGTH = 256
_PERSISTENT_OPTION_ID_MAX_LENGTH = 128


class WebhookConfigurationError(ValueError):
    """Raised when an enabled webhook lacks safe, complete configuration."""


class MalformedWebhookEvent(ValueError):
    """Raised for a body that cannot be safely normalized as a supported event."""


@dataclass(frozen=True)
class NormalizedInboundUpdate:
    """Minimal allowlisted inbox content, without provider profile fields."""

    provider_update_id: str
    provider_sequence: int
    event_kind: str
    normalized_payload: dict[str, object]
    rate_limit_subject_digest: bytes


@dataclass(frozen=True)
class IngressRateLimitResult:
    """Result of a single process-local fixed-window source limit."""

    allowed: bool
    retry_after_seconds: int


class IngressRateLimiter:
    """Bounded process-local fixed-window limiter keyed by the socket peer IP."""

    def __init__(self, max_buckets: int = _MAX_RATE_LIMIT_BUCKETS) -> None:
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, tuple[float, int]] = OrderedDict()
        self._max_buckets = max_buckets

    def allow(
        self,
        source: str,
        *,
        limit: int,
        window_seconds: int,
        now: float | None = None,
    ) -> IngressRateLimitResult:
        current = time.monotonic() if now is None else now
        with self._lock:
            existing = self._buckets.get(source)
            if existing is None or current - existing[0] >= window_seconds:
                self._buckets[source] = (current, 1)
                self._buckets.move_to_end(source)
                if len(self._buckets) > self._max_buckets:
                    self._buckets.popitem(last=False)
                return IngressRateLimitResult(True, 0)
            started_at, count = existing
            self._buckets.move_to_end(source)
            if count >= limit:
                remaining = max(1, int(window_seconds - (current - started_at) + 0.999))
                return IngressRateLimitResult(False, remaining)
            self._buckets[source] = (started_at, count + 1)
            return IngressRateLimitResult(True, 0)

    def clear(self) -> None:
        """Clear buckets for test isolation and explicit local reset only."""
        with self._lock:
            self._buckets.clear()


ingress_rate_limiter = IngressRateLimiter()


def ensure_webhook_configuration(settings: Settings) -> None:
    """Require every secret and trusted account value before accepting a body."""
    if not settings.telegram_webhook_enabled:
        raise WebhookConfigurationError("webhook_disabled")
    if (
        settings.telegram_webhook_bot_id is None
        or settings.telegram_webhook_secret_current is None
        or settings.telegram_link_token_pepper is None
    ):
        raise WebhookConfigurationError("webhook_configuration_missing")


def authenticate_webhook_secret(
    supplied_values: list[str], settings: Settings, *, now: datetime | None = None
) -> bool:
    """Compare a single supplied secret to active secrets using fixed-size digests."""
    if len(supplied_values) != 1 or settings.telegram_webhook_secret_current is None:
        return False
    supplied = supplied_values[0]
    supplied_digest = hashlib.sha256(
        supplied.encode("utf-8", errors="replace")
    ).digest()
    candidates = [settings.telegram_webhook_secret_current]
    current_time = datetime.now(UTC) if now is None else now.astimezone(UTC)
    if (
        settings.telegram_webhook_secret_previous is not None
        and settings.telegram_webhook_secret_previous_expires_at is not None
        and settings.telegram_webhook_secret_previous_expires_at.astimezone(UTC)
        > current_time
    ):
        candidates.append(settings.telegram_webhook_secret_previous)
    matched = False
    for candidate in candidates:
        expected = hashlib.sha256(candidate.get_secret_value().encode("ascii")).digest()
        matched = hmac.compare_digest(supplied_digest, expected) or matched
    return matched


def parse_strict_json(body: bytes) -> dict[str, Any] | None:
    """Parse strict UTF-8 JSON, rejecting duplicate keys and nonstandard constants."""

    def object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate key")
            value[key] = item
        return value

    def reject_constant(_value: str) -> None:
        raise ValueError("nonstandard JSON constant")

    try:
        parsed = json.loads(
            body.decode("utf-8", errors="strict"),
            object_pairs_hook=object_without_duplicates,
            parse_constant=reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def normalize_telegram_update(
    update: dict[str, Any], settings: Settings
) -> NormalizedInboundUpdate | None:
    """Return a minimal supported event; unsupported/malformed events return None."""
    if set(update) - {"update_id", "poll_answer", "message", "poll"}:
        return None
    update_id = update.get("update_id")
    if type(update_id) is not int or not 0 <= update_id <= _TELEGRAM_USER_ID_MAX:
        return None
    event_fields = [
        name for name in ("poll_answer", "message", "poll") if name in update
    ]
    if len(event_fields) != 1:
        return None
    pepper = settings.telegram_link_token_pepper
    bot_id = settings.telegram_webhook_bot_id
    if pepper is None or bot_id is None:
        raise WebhookConfigurationError("webhook_configuration_missing")
    key = pepper.get_secret_value().encode("ascii")
    update_key = str(update_id)

    if event_fields[0] == "poll_answer":
        normalized = _normalize_poll_answer(update["poll_answer"])
        if normalized is None:
            return None
        user_id, payload = normalized
        rate_digest = hmac.new(
            key,
            f"rate-limit:v1:telegram:{bot_id}:{user_id}".encode("ascii"),
            hashlib.sha256,
        ).digest()
        return NormalizedInboundUpdate(
            update_key, update_id, "poll_answer", payload, rate_digest
        )

    if event_fields[0] == "poll":
        poll_state = _normalize_poll_state(update["poll"])
        if poll_state is None:
            return None
        poll_id, is_closed = poll_state
        rate_digest = hmac.new(
            key,
            f"poll-state:v1:telegram:{bot_id}:{poll_id}".encode(),
            hashlib.sha256,
        ).digest()
        return NormalizedInboundUpdate(
            update_key,
            update_id,
            "poll_state",
            {"poll_id": poll_id, "is_closed": is_closed},
            rate_digest,
        )

    normalized_start = _normalize_private_start(update["message"])
    if normalized_start is None:
        return None
    user_id, token = normalized_start
    token_digest = hmac.new(key, token.encode("ascii"), hashlib.sha256).hexdigest()
    rate_digest = hmac.new(
        key,
        f"rate-limit:v1:telegram:{bot_id}:{user_id}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    return NormalizedInboundUpdate(
        update_key,
        update_id,
        "private_identity_start",
        {
            "provider_user_id": str(user_id),
            "link_token_digest": token_digest,
            "credential_key_version": settings.telegram_link_token_pepper_version,
        },
        rate_digest,
    )


def _normalize_poll_answer(value: object) -> tuple[int, dict[str, object]] | None:
    if not isinstance(value, dict):
        return None
    if set(value) - {
        "poll_id",
        "user",
        "voter_chat",
        "option_ids",
        "option_persistent_ids",
    }:
        return None
    if "voter_chat" in value:
        return None
    poll_id = value.get("poll_id")
    user = value.get("user")
    option_ids = value.get("option_ids")
    persistent_ids = value.get("option_persistent_ids")
    if (
        not _valid_identifier(poll_id, max_length=_POLL_ID_MAX_LENGTH)
        or not isinstance(user, dict)
        or type(user.get("id")) is not int
        or not 0 < user["id"] <= _TELEGRAM_USER_ID_MAX
        or user.get("is_bot") is not False
        or not _valid_option_indexes(option_ids)
        or not _valid_persistent_option_ids(persistent_ids)
        or len(option_ids) != len(persistent_ids)
    ):
        return None
    return user["id"], {
        "poll_id": poll_id,
        "provider_user_id": str(user["id"]),
        "option_ids": option_ids,
        "option_persistent_ids": persistent_ids,
    }


def _normalize_poll_state(value: object) -> tuple[str, bool] | None:
    """Keep only poll identity and closure state from Telegram's Poll object."""
    if not isinstance(value, dict):
        return None
    poll_id = value.get("id")
    is_closed = value.get("is_closed")
    if (
        not _valid_identifier(poll_id, max_length=_POLL_ID_MAX_LENGTH)
        or type(is_closed) is not bool
    ):
        return None
    return poll_id, is_closed


def _valid_option_indexes(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= 12
        and all(type(item) is int and 0 <= item <= 11 for item in value)
        and len(value) == len(set(value))
    )


def _valid_persistent_option_ids(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= 12
        and all(
            _valid_identifier(item, max_length=_PERSISTENT_OPTION_ID_MAX_LENGTH)
            for item in value
        )
        and len(value) == len(set(value))
    )


def _valid_identifier(value: object, *, max_length: int) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= max_length:
        return False
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return False
    return value.strip() == value and all(
        unicodedata.category(character) not in {"Cc", "Cs"} for character in value
    )


def _normalize_private_start(value: object) -> tuple[int, str] | None:
    if not isinstance(value, dict):
        return None
    chat = value.get("chat")
    user = value.get("from")
    text = value.get("text")
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "private"
        or type(chat.get("id")) is not int
        or not isinstance(user, dict)
        or type(user.get("id")) is not int
        or not 0 < user["id"] <= _TELEGRAM_USER_ID_MAX
        or user.get("id") != chat["id"]
        or user.get("is_bot") is not False
        or not isinstance(text, str)
    ):
        return None
    match = _START_PAYLOAD.fullmatch(text)
    if match is None:
        return None
    return user["id"], match.group(1)
