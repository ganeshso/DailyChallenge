"""Focused tests for strict chat identifiers and Telegram permission verification."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.modules.groups.models import LearningGroup
from app.modules.telegram_groups import services
from app.modules.telegram_groups.routes import router
from app.modules.telegram_groups.schemas import TelegramMappingRequest
from app.modules.telegram_groups.services import _verify_destination
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
)


@pytest.mark.parametrize("chat_id", [0, True, 2**63, -(2**63) - 1, "-123"])
def test_mapping_request_rejects_invalid_chat_identifiers(chat_id: object) -> None:
    with pytest.raises(ValidationError):
        TelegramMappingRequest.model_validate({"telegram_chat_id": chat_id})


@pytest.mark.parametrize("chat_id", [-123456789, 123456789, 2**63 - 1, -(2**63)])
def test_mapping_request_accepts_nonzero_signed_bigint(chat_id: int) -> None:
    assert TelegramMappingRequest(telegram_chat_id=chat_id).telegram_chat_id == chat_id


@pytest.mark.parametrize(
    ("status", "member_fields", "permissions", "allowed"),
    [
        ("administrator", {}, {}, True),
        ("creator", {}, {}, True),
        ("member", {}, {"can_send_polls": True}, True),
        ("member", {}, {"can_send_polls": False}, False),
        ("member", {}, {}, False),
        ("restricted", {"is_member": True, "can_send_polls": True}, {}, True),
        ("restricted", {"is_member": False, "can_send_polls": True}, {}, False),
        ("left", {}, {}, False),
        ("unknown", {}, {}, False),
    ],
)
def test_poll_permission_verification_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    member_fields: dict,
    permissions: dict,
    allowed: bool,
) -> None:
    class Client:
        def __init__(self, settings, transport=None):
            pass

        def verify_connectivity(self):
            return SimpleNamespace(bot_id=7)

        def get_chat(self, chat_id):
            return {"id": chat_id, "type": "supergroup", "permissions": permissions}

        def get_chat_member(self, chat_id, user_id):
            return {
                "user": {"id": 7, "is_bot": True},
                "status": status,
                **member_fields,
            }

    monkeypatch.setattr(
        "app.modules.telegram_groups.services.TelegramBotClient", Client
    )
    if allowed:
        _verify_destination(-123, None)
    else:
        with pytest.raises(HTTPException) as error:
            _verify_destination(-123, None)
        assert error.value.status_code == 422


def test_mapping_verification_rejects_chat_id_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Client:
        def __init__(self, settings, transport=None):
            pass

        def verify_connectivity(self):
            return SimpleNamespace(bot_id=7)

        def get_chat(self, chat_id):
            return {"id": chat_id - 1, "type": "group"}

        def get_chat_member(self, chat_id, user_id):
            return {"user": {"id": 7, "is_bot": True}, "status": "administrator"}

    monkeypatch.setattr(
        "app.modules.telegram_groups.services.TelegramBotClient", Client
    )
    with pytest.raises(HTTPException):
        _verify_destination(-123, None)


def test_teacher_ownership_is_required_for_mapping_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = ActiveUserProfile(
        UserProfile(id=uuid4(), display_name="Teacher"),
        frozenset({ApplicationRole.TEACHER}),
    )
    group = SimpleNamespace(owner_user_profile_id=uuid4())
    monkeypatch.setattr(
        services.group_repository, "get_group", lambda *args, **kwargs: group
    )
    with pytest.raises(HTTPException) as error:
        services.get_mapping(Mock(), teacher, uuid4())
    assert error.value.status_code == 404


def test_student_cannot_access_mapping_routes() -> None:
    student = ActiveUserProfile(
        UserProfile(id=uuid4(), display_name="Student"), frozenset()
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_active_profile] = lambda: student
    app.dependency_overrides[get_user_session] = lambda: Mock()
    result = TestClient(app).get(f"/api/v1/groups/{uuid4()}/telegram-mapping")
    assert result.status_code == 403


def test_teacher_cannot_register_telegram_mapping() -> None:
    teacher = ActiveUserProfile(
        UserProfile(id=uuid4(), display_name="Teacher"),
        frozenset({ApplicationRole.TEACHER}),
    )
    session = Mock()
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_active_profile] = lambda: teacher
    app.dependency_overrides[get_user_session] = lambda: session

    result = TestClient(app).put(
        f"/api/v1/groups/{uuid4()}/telegram-mapping",
        json={"telegram_chat_id": -123},
    )

    assert result.status_code == 403
    session.add.assert_not_called()
    session.commit.assert_not_called()


def test_stale_mapping_state_is_rejected_after_telegram_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = ActiveUserProfile(
        UserProfile(id=uuid4(), display_name="Admin"),
        frozenset({ApplicationRole.ADMIN}),
    )
    group_id = uuid4()
    now = datetime.now(UTC)
    original = LearningGroup(
        id=group_id,
        name="Group",
        owner_user_profile_id=uuid4(),
        status="active",
        created_at=now,
        updated_at=now,
    )
    changed = LearningGroup(
        id=group_id,
        name="Changed group",
        owner_user_profile_id=original.owner_user_profile_id,
        status="active",
        created_at=now,
        updated_at=now.replace(microsecond=(now.microsecond + 1) % 1_000_000),
    )
    monkeypatch.setattr(
        services.group_repository, "get_group", Mock(side_effect=[original, changed])
    )
    monkeypatch.setattr(services.repository, "get_mapping", Mock(return_value=None))
    monkeypatch.setattr(services, "_verify_destination", lambda *_: None)
    session = Mock()
    with pytest.raises(HTTPException) as error:
        services.save_mapping(session, admin, group_id, -123)
    assert error.value.status_code == 409
    session.add.assert_not_called()
    session.commit.assert_not_called()


@pytest.mark.parametrize(
    ("field", "malformed"),
    [
        ("chat_type", []),
        ("chat_type", {"type": "group"}),
        ("member_status", []),
        ("member_status", {"status": "administrator"}),
    ],
)
def test_malformed_telegram_response_returns_sanitized_422_without_persistence(
    monkeypatch: pytest.MonkeyPatch, field: str, malformed: object
) -> None:
    admin_id = uuid4()
    group_id = uuid4()
    now = datetime.now(UTC)
    group = LearningGroup(
        id=group_id,
        name="Group",
        owner_user_profile_id=uuid4(),
        status="active",
        created_at=now,
        updated_at=now,
    )

    class MalformedResponseClient:
        def __init__(self, settings, transport=None):
            pass

        def verify_connectivity(self):
            return SimpleNamespace(bot_id=7)

        def get_chat(self, chat_id):
            chat_type = malformed if field == "chat_type" else "group"
            return {"id": chat_id, "type": chat_type}

        def get_chat_member(self, chat_id, user_id):
            member_status = malformed if field == "member_status" else "administrator"
            return {
                "user": {"id": 7, "is_bot": True},
                "status": member_status,
            }

    monkeypatch.setattr(
        services.group_repository, "get_group", lambda *args, **kwargs: group
    )
    monkeypatch.setattr(
        services.repository, "get_mapping", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(services, "TelegramBotClient", MalformedResponseClient)
    session = Mock()
    admin = ActiveUserProfile(
        UserProfile(id=admin_id, display_name="Admin"),
        frozenset({ApplicationRole.ADMIN}),
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_active_profile] = lambda: admin
    app.dependency_overrides[get_user_session] = lambda: session

    result = TestClient(app).put(
        f"/api/v1/groups/{group_id}/telegram-mapping",
        json={"telegram_chat_id": -123},
    )

    assert result.status_code == 422
    assert result.json()["detail"] in {
        "Telegram destination is not an eligible group.",
        "Telegram bot membership could not be verified.",
    }
    assert "['" not in result.text and "{'" not in result.text
    session.add.assert_not_called()
    session.commit.assert_not_called()
