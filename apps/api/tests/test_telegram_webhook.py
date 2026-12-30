"""Focused tests for authenticated Telegram webhook intake and normalization."""

import threading
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.modules.messaging import webhook_routes
from app.modules.messaging.inbound_repository import ReceiptResult
from app.modules.messaging.telegram_webhook import (
    IngressRateLimiter,
    authenticate_webhook_secret,
    normalize_telegram_update,
    parse_strict_json,
)

CURRENT_SECRET = "c" * 43
PREVIOUS_SECRET = "p" * 43
LINK_PEPPER = "k" * 43
LINK_TOKEN = "A_123-xyz"


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "telegram_webhook_enabled": True,
        "telegram_webhook_bot_id": 987654321,
        "telegram_webhook_secret_current": SecretStr(CURRENT_SECRET),
        "telegram_webhook_secret_previous": None,
        "telegram_webhook_secret_previous_expires_at": None,
        "telegram_link_token_pepper": SecretStr(LINK_PEPPER),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _poll_update(update_id: int = 12) -> dict:
    return {
        "update_id": update_id,
        "poll_answer": {
            "poll_id": "poll-1",
            "user": {
                "id": 321,
                "is_bot": False,
                "first_name": "Not retained",
                "username": "not_retained",
            },
            "option_ids": [1],
            "option_persistent_ids": ["option-persistent-2"],
        },
    }


def _start_update(update_id: int = 13, token: str = LINK_TOKEN) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": 5,
            "date": 123,
            "chat": {"id": 456, "type": "private"},
            "from": {
                "id": 456,
                "is_bot": False,
                "first_name": "Not retained",
                "username": "not_retained",
            },
            "text": f"/start {token}",
        },
    }


def _test_client(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    *,
    base_url: str = "https://testserver",
) -> TestClient:
    monkeypatch.setattr(webhook_routes, "get_settings", lambda: settings)
    webhook_routes.ingress_rate_limiter.clear()
    app = FastAPI()
    app.include_router(webhook_routes.router, prefix="/api/v1")
    return TestClient(app, base_url=base_url)


def test_secret_rotation_accepts_only_current_and_unexpired_previous() -> None:
    now = datetime.now(UTC)
    settings = _settings(
        telegram_webhook_secret_previous=SecretStr(PREVIOUS_SECRET),
        telegram_webhook_secret_previous_expires_at=now + timedelta(hours=23),
    )
    assert authenticate_webhook_secret([CURRENT_SECRET], settings, now=now)
    assert authenticate_webhook_secret([PREVIOUS_SECRET], settings, now=now)
    assert not authenticate_webhook_secret(
        [PREVIOUS_SECRET], settings, now=now + timedelta(hours=24)
    )
    assert not authenticate_webhook_secret([CURRENT_SECRET, PREVIOUS_SECRET], settings)
    assert not authenticate_webhook_secret(["wrong"], settings)


def test_poll_state_update_retains_only_original_poll_identity_and_closed_flag() -> (
    None
):
    update = {
        "update_id": 84,
        "poll": {
            "id": "original-poll",
            "is_closed": True,
            "question": "must not be retained",
            "options": [{"text": "answer", "voter_count": 9}],
            "total_voter_count": 9,
        },
    }

    normalized = normalize_telegram_update(update, _settings())

    assert normalized is not None
    assert normalized.event_kind == "poll_state"
    assert normalized.normalized_payload == {
        "poll_id": "original-poll",
        "is_closed": True,
    }


@pytest.mark.parametrize(
    "poll",
    (
        {"id": "", "is_closed": True},
        {"id": "original-poll", "is_closed": "true"},
        {"id": "original-poll"},
    ),
)
def test_poll_state_update_rejects_missing_or_invalid_closure_fields(
    poll: dict,
) -> None:
    assert (
        normalize_telegram_update({"update_id": 85, "poll": poll}, _settings()) is None
    )


def test_settings_reject_malformed_or_overlong_rotation() -> None:
    with pytest.raises(ValidationError):
        _settings(telegram_webhook_secret_current=SecretStr("short"))
    with pytest.raises(ValidationError):
        _settings(telegram_webhook_secret_previous=SecretStr(PREVIOUS_SECRET))
    with pytest.raises(ValidationError):
        _settings(
            telegram_webhook_secret_previous=SecretStr(PREVIOUS_SECRET),
            telegram_webhook_secret_previous_expires_at=datetime.now(UTC)
            + timedelta(hours=25),
        )


def test_strict_json_rejects_duplicate_keys_constants_and_deep_nesting() -> None:
    assert parse_strict_json(b'{"update_id":1,"update_id":2}') is None
    assert parse_strict_json(b'{"value":NaN}') is None
    assert parse_strict_json(b"\xff") is None
    assert parse_strict_json(b"[]") is None
    deeply_nested = b'{"value":' + b"[" * 2000 + b"]" * 2000 + b"}"
    assert parse_strict_json(deeply_nested) is None


def test_poll_answer_is_normalized_without_user_profile_fields() -> None:
    event = normalize_telegram_update(_poll_update(), _settings())
    assert event is not None
    assert event.provider_update_id == "12"
    assert event.provider_sequence == 12
    assert event.event_kind == "poll_answer"
    assert event.normalized_payload == {
        "poll_id": "poll-1",
        "provider_user_id": "321",
        "option_ids": [1],
        "option_persistent_ids": ["option-persistent-2"],
    }
    assert "Not retained" not in repr(event)
    assert "not_retained" not in repr(event)


@pytest.mark.parametrize(
    "change",
    [
        {"voter_chat": {"id": -100}},
        {"user": {"id": True, "is_bot": False}},
        {"option_ids": [1], "option_persistent_ids": []},
        {"option_ids": [1, 1], "option_persistent_ids": ["a", "b"]},
        {"option_ids": [12], "option_persistent_ids": ["a"]},
        {"extra": "reject"},
    ],
)
def test_poll_answer_rejects_unsupported_or_malformed_fields(change: dict) -> None:
    update = _poll_update()
    update["poll_answer"].update(change)
    assert normalize_telegram_update(update, _settings()) is None


def test_empty_option_arrays_are_retained_as_withdrawal() -> None:
    update = _poll_update()
    update["poll_answer"]["option_ids"] = []
    update["poll_answer"]["option_persistent_ids"] = []
    event = normalize_telegram_update(update, _settings())
    assert event is not None
    assert event.normalized_payload["option_ids"] == []
    assert event.normalized_payload["option_persistent_ids"] == []


def test_private_start_stores_canonical_user_id_and_hmac_only() -> None:
    normalized = normalize_telegram_update(_start_update(), _settings())
    assert normalized is not None
    assert normalized.event_kind == "private_identity_start"
    assert normalized.normalized_payload["provider_user_id"] == "456"
    assert normalized.normalized_payload["credential_key_version"] == "v1"
    assert LINK_TOKEN not in repr(normalized.normalized_payload)
    assert normalized.normalized_payload["link_token_digest"] != LINK_TOKEN


@pytest.mark.parametrize(
    "change",
    [
        {"poll_id": "contains\x00nul"},
        {"poll_id": "contains\ud800surrogate"},
        {"option_persistent_ids": ["contains\x00nul"]},
        {"option_persistent_ids": ["contains\ud800surrogate"]},
    ],
)
def test_poll_answer_rejects_invalid_unicode_and_nul_identifiers(change: dict) -> None:
    update = _poll_update()
    update["poll_answer"].update(change)
    assert normalize_telegram_update(update, _settings()) is None


@pytest.mark.parametrize(
    "message",
    [
        {
            "chat": {"id": 123, "type": "group"},
            "from": {"id": 123, "is_bot": False},
            "text": f"/start {LINK_TOKEN}",
        },
        {
            "chat": {"id": 123, "type": "private"},
            "from": {"id": 124, "is_bot": False},
            "text": f"/start {LINK_TOKEN}",
        },
        {
            "chat": {"id": 123, "type": "private"},
            "from": {"id": 123, "is_bot": True},
            "text": f"/start {LINK_TOKEN}",
        },
        {
            "chat": {"id": 123, "type": "private"},
            "from": {"id": 123, "is_bot": False},
            "text": "/start",
        },
    ],
)
def test_private_start_rejects_group_or_invalid_sender(message: dict) -> None:
    assert (
        normalize_telegram_update({"update_id": 1, "message": message}, _settings())
        is None
    )


def test_ingress_limiter_is_bounded_fixed_window() -> None:
    limiter = IngressRateLimiter(max_buckets=2)
    assert limiter.allow("peer-a", limit=1, window_seconds=10, now=0).allowed
    limited = limiter.allow("peer-a", limit=1, window_seconds=10, now=1)
    assert not limited.allowed
    assert limited.retry_after_seconds == 9
    assert limiter.allow("peer-a", limit=1, window_seconds=10, now=10).allowed


def test_disabled_and_missing_configuration_fail_before_body_or_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disabled = _test_client(monkeypatch, _settings(telegram_webhook_enabled=False))
    monkeypatch.setattr(
        webhook_routes,
        "get_session_factory",
        lambda *_args: (_ for _ in ()).throw(AssertionError("database accessed")),
    )
    assert disabled.post("/api/v1/webhooks/telegram", content=b"{").status_code == 404

    missing = _test_client(
        monkeypatch,
        _settings(telegram_webhook_secret_current=None),
    )
    response = missing.post("/api/v1/webhooks/telegram", content=b"{")
    assert response.status_code == 503
    assert response.json() == {"detail": "Webhook unavailable."}


def test_insecure_transport_is_rejected_even_with_forwarded_https_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _test_client(monkeypatch, _settings(), base_url="http://testserver")
    monkeypatch.setattr(
        webhook_routes,
        "parse_strict_json",
        lambda *_args: (_ for _ in ()).throw(AssertionError("body parsed")),
    )
    monkeypatch.setattr(
        webhook_routes,
        "get_session_factory",
        lambda *_args: (_ for _ in ()).throw(AssertionError("database accessed")),
    )
    response = client.post(
        "/api/v1/webhooks/telegram",
        content=b"{}",
        headers={
            "X-Telegram-Bot-Api-Secret-Token": CURRENT_SECRET,
            "X-Forwarded-Proto": "https",
        },
    )
    assert response.status_code == 400
    assert response.json() == {"detail": "HTTPS is required."}


def test_secure_transport_accepts_supported_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _test_client(monkeypatch, _settings())
    captured: list[object] = []
    event_loop_threads: list[int] = []
    database_threads: list[int] = []

    def persist(_session, _settings, normalized):
        captured.append(normalized)
        database_threads.append(threading.get_ident())
        return ReceiptResult(accepted=True)

    real_run_in_threadpool = webhook_routes.run_in_threadpool

    async def observe_threadpool(function, *args):
        event_loop_threads.append(threading.get_ident())
        return await real_run_in_threadpool(function, *args)

    session = Mock()
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(webhook_routes, "persist_inbound_update", persist)
    monkeypatch.setattr(webhook_routes, "run_in_threadpool", observe_threadpool)
    monkeypatch.setattr(
        webhook_routes, "get_session_factory", lambda *_args: lambda: session
    )
    response = client.post(
        "/api/v1/webhooks/telegram",
        json=_poll_update(),
        headers={"X-Telegram-Bot-Api-Secret-Token": CURRENT_SECRET},
    )
    assert response.status_code == 200
    assert len(captured) == 1
    session.commit.assert_called_once()
    assert event_loop_threads[0] != database_threads[0]


@pytest.mark.parametrize("content_length", ["invalid", "9" * 5000])
def test_malformed_or_unbounded_content_length_is_rejected_without_persistence(
    monkeypatch: pytest.MonkeyPatch, content_length: str
) -> None:
    client = _test_client(monkeypatch, _settings())
    monkeypatch.setattr(
        webhook_routes,
        "get_session_factory",
        lambda *_args: (_ for _ in ()).throw(AssertionError("database accessed")),
    )
    response = client.post(
        "/api/v1/webhooks/telegram",
        content=b"{}",
        headers={
            "X-Telegram-Bot-Api-Secret-Token": CURRENT_SECRET,
            "Content-Length": content_length,
        },
    )
    assert response.status_code == 413


@pytest.mark.parametrize(
    "body",
    [
        b'{"update_id":1,"poll_answer":' + b"[" * 2000 + b"]" * 2000 + b"}",
        b'{"update_id":1,"poll_answer":{"poll_id":"bad\\u0000id","user":{"id":2,"is_bot":false},"option_ids":[],"option_persistent_ids":[]}}',
        b'{"update_id":1,"poll_answer":{"poll_id":"bad\\ud800id","user":{"id":2,"is_bot":false},"option_ids":[],"option_persistent_ids":[]}}',
    ],
)
def test_deep_or_invalid_identifier_json_is_acknowledged_without_persistence(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    client = _test_client(monkeypatch, _settings())
    monkeypatch.setattr(
        webhook_routes,
        "get_session_factory",
        lambda *_args: (_ for _ in ()).throw(AssertionError("database accessed")),
    )
    response = client.post(
        "/api/v1/webhooks/telegram",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Telegram-Bot-Api-Secret-Token": CURRENT_SECRET,
        },
    )
    assert response.status_code == 200
    assert response.content == b""


def test_invalid_secret_is_rejected_before_body_parse_or_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _test_client(monkeypatch, _settings())
    monkeypatch.setattr(
        webhook_routes,
        "parse_strict_json",
        lambda *_args: (_ for _ in ()).throw(AssertionError("body parsed")),
    )
    monkeypatch.setattr(
        webhook_routes,
        "get_session_factory",
        lambda *_args: (_ for _ in ()).throw(AssertionError("database accessed")),
    )
    response = client.post(
        "/api/v1/webhooks/telegram",
        content=b"not-json",
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
    )
    assert response.status_code == 401
    assert "wrong" not in response.text


def test_oversized_body_is_rejected_after_auth_without_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _test_client(monkeypatch, _settings())
    monkeypatch.setattr(
        webhook_routes,
        "parse_strict_json",
        lambda *_args: (_ for _ in ()).throw(AssertionError("body parsed")),
    )
    response = client.post(
        "/api/v1/webhooks/telegram",
        content=b"x" * (16 * 1024 + 1),
        headers={"X-Telegram-Bot-Api-Secret-Token": CURRENT_SECRET},
    )
    assert response.status_code == 413


@pytest.mark.parametrize(
    "body",
    [b"{", b'{"update_id":1,"edited_message":{}}', b'{"update_id":1,"poll_answer":{}}'],
)
def test_malformed_and_unsupported_updates_are_acknowledged_without_storage(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    client = _test_client(monkeypatch, _settings())
    monkeypatch.setattr(
        webhook_routes,
        "get_session_factory",
        lambda *_args: (_ for _ in ()).throw(AssertionError("database accessed")),
    )
    response = client.post(
        "/api/v1/webhooks/telegram",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Telegram-Bot-Api-Secret-Token": CURRENT_SECRET,
        },
    )
    assert response.status_code == 200
    assert response.content == b""


def test_supported_update_commits_after_normalization_and_ignores_forwarded_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _test_client(
        monkeypatch,
        _settings(telegram_webhook_rate_limit_requests=1),
    )
    session = Mock()
    sessions = Mock(return_value=session)
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(webhook_routes, "get_session_factory", lambda *_args: sessions)
    captured: list[object] = []

    def persist(_session, _settings, normalized):
        captured.append(normalized)
        return ReceiptResult(accepted=True)

    monkeypatch.setattr(webhook_routes, "persist_inbound_update", persist)
    headers = {
        "Content-Type": "application/json",
        "X-Telegram-Bot-Api-Secret-Token": CURRENT_SECRET,
    }
    first = client.post(
        "/api/v1/webhooks/telegram",
        json=_poll_update(),
        headers={**headers, "X-Forwarded-For": "203.0.113.10"},
    )
    second = client.post(
        "/api/v1/webhooks/telegram",
        json=_poll_update(14),
        headers={**headers, "X-Forwarded-For": "198.51.100.12"},
    )
    assert first.status_code == 200
    assert second.status_code == 429
    assert len(captured) == 1
    assert captured[0].provider_update_id == "12"
    session.commit.assert_called_once()


def test_database_commit_failure_is_retryable_and_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _test_client(monkeypatch, _settings())
    session = Mock()
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=False)
    session.commit.side_effect = SQLAlchemyError("secret payload must not escape")
    monkeypatch.setattr(
        webhook_routes, "get_session_factory", lambda *_args: lambda: session
    )
    monkeypatch.setattr(
        webhook_routes,
        "persist_inbound_update",
        lambda *_args: ReceiptResult(accepted=True),
    )
    response = client.post(
        "/api/v1/webhooks/telegram",
        json=_poll_update(),
        headers={"X-Telegram-Bot-Api-Secret-Token": CURRENT_SECRET},
    )
    assert response.status_code == 503
    assert "secret payload" not in response.text
    assert response.headers["Retry-After"] == "3"
