"""Database-free tests for profile API and role authorization behavior."""

from collections.abc import Iterator
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.database import DatabaseConfigurationError
from app.modules.auth.dependencies import AuthenticatedUser, get_current_user
from app.modules.users import services as user_services
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.routes import router as users_router
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
    require_roles,
)


def make_client(
    profile: UserProfile | None,
    roles: list[ApplicationRole] | None = None,
    *,
    subject: str | None = None,
) -> tuple[TestClient, Mock]:
    session = Mock(spec=Session)
    if profile is not None and profile.account_status is None:
        profile.account_status = "active"
    session.get.return_value = profile
    result = Mock()
    result.all.return_value = roles or []
    session.scalars.return_value = result

    app = FastAPI()
    app.include_router(users_router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        subject or str(uuid4())
    )
    app.dependency_overrides[get_user_session] = lambda: session
    return TestClient(app), session


def test_get_me_returns_profile_and_stored_roles() -> None:
    identity = uuid4()
    profile = UserProfile(id=identity, display_name="A Teacher")
    client, _ = make_client(
        profile, [ApplicationRole.TEACHER, ApplicationRole.ADMIN], subject=str(identity)
    )

    response = client.get("/api/v1/users/me")

    assert response.status_code == 200
    assert response.json() == {
        "user_id": str(identity),
        "display_name": "A Teacher",
        "account_status": "active",
        "roles": ["admin", "teacher"],
    }


@pytest.mark.parametrize(
    "roles",
    [
        [ApplicationRole.ADMIN],
        [ApplicationRole.TEACHER],
        [ApplicationRole.ADMIN, ApplicationRole.TEACHER],
        [],
    ],
)
def test_profile_roles_are_resolved_from_stored_assignments(
    roles: list[ApplicationRole],
) -> None:
    identity = uuid4()
    client, _ = make_client(
        UserProfile(id=identity, display_name="Staff"), roles, subject=str(identity)
    )
    response = client.get("/api/v1/users/me?role=admin&user_id=attacker")
    assert response.status_code == 200
    assert response.json()["roles"] == sorted(role.value for role in roles)
    assert response.json()["user_id"] == str(identity)


def test_patch_me_normalizes_and_persists_only_display_name() -> None:
    identity = uuid4()
    profile = UserProfile(id=identity, display_name="Before")
    client, session = make_client(
        profile, [ApplicationRole.TEACHER], subject=str(identity)
    )

    response = client.patch("/api/v1/users/me", json={"display_name": "  New Name  "})

    assert response.status_code == 200
    assert response.json()["display_name"] == "New Name"
    assert response.json()["roles"] == ["teacher"]
    assert profile.display_name == "New Name"
    session.get.assert_called_once_with(UserProfile, identity)
    session.commit.assert_called_once_with()


@pytest.mark.parametrize("status_value", ["suspended", "deactivated"])
def test_inactive_profiles_are_forbidden(status_value: str) -> None:
    profile = UserProfile(id=uuid4(), display_name="Inactive")
    profile.account_status = status_value
    client, _ = make_client(profile)
    response = client.get("/api/v1/users/me")
    assert response.status_code == 403


def test_missing_profile_is_forbidden() -> None:
    client, _ = make_client(None)
    assert client.get("/api/v1/users/me").status_code == 403


def test_malformed_verified_uuid_returns_401_before_role_lookup() -> None:
    client, session = make_client(None, subject="not-a-uuid")
    response = client.get("/api/v1/users/me")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    session.scalars.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {"display_name": ""},
        {"display_name": "  \t  "},
        {"display_name": "x" * 121},
        {"display_name": "Valid", "user_id": str(uuid4())},
        {"display_name": "Valid", "account_status": "suspended"},
        {"display_name": "Valid", "roles": ["admin"]},
    ],
)
def test_patch_rejects_invalid_names_and_identity_or_role_manipulation(
    payload: dict[str, object],
) -> None:
    profile = UserProfile(id=uuid4(), display_name="Before")
    client, session = make_client(profile)
    response = client.patch("/api/v1/users/me", json=payload)
    assert response.status_code == 422
    session.commit.assert_not_called()


@pytest.mark.parametrize("failure", ["profile", "roles"])
def test_database_read_failures_are_sanitized(failure: str) -> None:
    client, session = make_client(UserProfile(id=uuid4(), display_name="Name"))
    db_error = OperationalError("SELECT", {}, RuntimeError("secret detail"), False)
    if failure == "profile":
        session.get.side_effect = db_error
    else:
        session.scalars.side_effect = db_error
    response = client.get("/api/v1/users/me")
    assert response.status_code == 503
    assert response.json() == {"detail": "Database is unavailable."}
    assert "secret detail" not in response.text


def test_database_configuration_failure_is_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable() -> Iterator[Session]:
        raise DatabaseConfigurationError("private configuration detail")
        yield Mock(spec=Session)

    monkeypatch.setattr(user_services, "get_db_session", unavailable)
    with pytest.raises(HTTPException) as raised:
        next(get_user_session())
    assert raised.value.status_code == 503
    assert raised.value.detail == "Database is unavailable."
    assert "private configuration detail" not in str(raised.value)


def test_database_update_failure_is_sanitized() -> None:
    profile = UserProfile(id=uuid4(), display_name="Before")
    client, session = make_client(profile)
    session.commit.side_effect = OperationalError(
        "UPDATE", {}, RuntimeError("secret update detail"), False
    )
    response = client.patch("/api/v1/users/me", json={"display_name": "After"})
    assert response.status_code == 503
    assert response.json() == {"detail": "Database is unavailable."}
    assert "secret update detail" not in response.text


@pytest.mark.parametrize(
    ("roles", "required", "expected"),
    [
        (frozenset({ApplicationRole.ADMIN}), ApplicationRole.ADMIN, 200),
        (frozenset({ApplicationRole.TEACHER}), ApplicationRole.TEACHER, 200),
        (frozenset({ApplicationRole.TEACHER}), ApplicationRole.ADMIN, 403),
        (frozenset(), ApplicationRole.ADMIN, 403),
    ],
)
def test_reusable_role_dependency_allows_only_stored_required_role(
    roles: frozenset[ApplicationRole],
    required: ApplicationRole,
    expected: int,
) -> None:
    current = ActiveUserProfile(
        profile=UserProfile(id=uuid4(), display_name="Member"), roles=roles
    )
    app = FastAPI()

    @app.get("/staff")
    def staff(
        _: ActiveUserProfile = Depends(require_roles(required)),
    ) -> dict[str, str]:
        return {"ok": "yes"}

    app.dependency_overrides[get_active_profile] = lambda: current
    assert TestClient(app).get("/staff").status_code == expected


def test_role_dependency_requires_at_least_one_role() -> None:
    with pytest.raises(ValueError, match="At least one application role"):
        require_roles()
