"""DC-66 identity route authorization and configuration tests."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.modules.messaging.identity_routes import router
from app.modules.messaging.identity_service import IssuedTelegramLink
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
)


def make_client(roles: frozenset[ApplicationRole]) -> tuple[TestClient, Mock]:
    profile_id = uuid4()
    profile = UserProfile(id=profile_id, display_name="Test Admin")
    active = ActiveUserProfile(profile, roles)
    session = Mock()
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_active_profile] = lambda: active
    app.dependency_overrides[get_user_session] = lambda: session
    return TestClient(app), session


def test_link_issue_is_admin_only_and_response_is_not_cached(monkeypatch) -> None:
    student_id = uuid4()
    client, session = make_client(frozenset({ApplicationRole.ADMIN}))
    monkeypatch.setattr(
        "app.modules.messaging.identity_routes.get_settings",
        lambda: Settings(
            telegram_webhook_enabled=True,
            telegram_webhook_bot_id=123,
            telegram_webhook_secret_current=SecretStr("B" * 43),
            telegram_bot_username="trusted_test_bot",
            telegram_link_token_pepper=SecretStr("A" * 43),
        ),
    )
    monkeypatch.setattr(
        "app.modules.messaging.identity_routes.issue_telegram_link",
        lambda *args, **kwargs: IssuedTelegramLink(
            "https://t.me/trusted_test_bot?start=opaque", "2026-12-25T12:00:00Z"
        ),
    )

    response = client.post(
        f"/api/v1/admin/students/{student_id}/telegram-identity-link"
    )

    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store, private"
    assert response.headers["pragma"] == "no-cache"
    assert response.json()["deep_link"].endswith("start=opaque")
    session.assert_not_called()


@pytest.mark.parametrize("username", ["", "bad name", "a", "@bad-name", "x" * 33])
def test_telegram_bot_username_rejects_untrusted_format(username: str) -> None:
    with pytest.raises(ValidationError):
        Settings(telegram_bot_username=username)


def test_telegram_bot_username_normalizes_optional_at_prefix() -> None:
    assert (
        Settings(telegram_bot_username="@trusted_test_bot").telegram_bot_username
        == "trusted_test_bot"
    )


def test_teacher_cannot_issue_telegram_link() -> None:
    client, _ = make_client(frozenset({ApplicationRole.TEACHER}))

    response = client.post(f"/api/v1/admin/students/{uuid4()}/telegram-identity-link")

    assert response.status_code == 403
