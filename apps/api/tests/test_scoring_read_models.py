"""Database-free API contract and percentage tests for staff read models."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.modules.auth.dependencies import AuthenticatedUser, get_current_user
from app.modules.scoring import read_models
from app.modules.scoring.read_schemas import (
    BadgeCounts,
    GroupLeaderboardResponse,
    LeaderboardEntryResponse,
    StudentProgressResponse,
)
from app.modules.scoring.routes import router
from app.modules.scoring.services import settle_challenge
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
)


def _current(*roles: ApplicationRole) -> ActiveUserProfile:
    return ActiveUserProfile(
        profile=UserProfile(id=uuid4(), display_name="Staff", account_status="active"),
        roles=frozenset(roles),
    )


def _client(current: ActiveUserProfile | None = None) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_user_session] = lambda: Mock(spec=Session)
    if current is not None:
        app.dependency_overrides[get_active_profile] = lambda: current
    return TestClient(app)


def test_progress_percentage_uses_one_decimal_and_null_zero_denominator() -> None:
    assert read_models._percentage(1, 3) == 33.3
    assert read_models._percentage(1, 6) == 16.7
    assert read_models._percentage(0, 0) is None


def test_read_routes_are_registered_with_allowlisted_contract_fields() -> None:
    client = _client(_current(ApplicationRole.ADMIN))
    paths = client.get("/openapi.json").json()["paths"]
    leaderboard = "/api/v1/groups/{group_id}/leaderboard"
    progress = "/api/v1/groups/{group_id}/students/{student_id}/progress"
    assert set(paths[leaderboard]) == {"get"}
    assert set(paths[progress]) == {"get"}
    assert set(GroupLeaderboardResponse.model_fields) == {
        "learning_group_id",
        "as_of",
        "entries",
    }
    assert set(LeaderboardEntryResponse.model_fields) == {
        "student_id",
        "display_name",
        "total_points",
        "rank",
        "badge_counts",
    }
    assert set(StudentProgressResponse.model_fields) == {
        "learning_group_id",
        "student_id",
        "display_name",
        "settled_challenges_count",
        "answered_count",
        "correct_count",
        "incorrect_count",
        "retracted_count",
        "no_response_count",
        "unanswered_count",
        "answer_rate",
        "correctness_rate",
        "total_points",
        "badge_counts",
    }
    assert set(BadgeCounts.model_fields) == {"daily_star", "maths_explorer"}


def test_read_routes_require_authentication_and_staff_role() -> None:
    group_id = uuid4()
    unauthenticated = _client()
    assert (
        unauthenticated.get(f"/api/v1/groups/{group_id}/leaderboard").status_code == 401
    )

    nonstaff = _client(_current())
    response = nonstaff.get(f"/api/v1/groups/{group_id}/leaderboard")
    assert response.status_code == 403


@pytest.mark.parametrize("account_status", ["suspended", "deactivated"])
def test_read_routes_reject_inactive_application_profiles(
    account_status: str,
) -> None:
    inactive = UserProfile(
        id=uuid4(), display_name="Inactive", account_status=account_status
    )
    session = Mock(spec=Session)
    session.get.return_value = inactive
    session.scalars.return_value.all.return_value = [ApplicationRole.ADMIN]
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        user_id=str(inactive.id)
    )
    app.dependency_overrides[get_user_session] = lambda: session

    response = TestClient(app).get(
        f"/api/v1/groups/{uuid4()}/leaderboard",
        headers={"Authorization": "Bearer test"},
    )
    assert response.status_code == 403
    session.scalars.assert_not_called()


def test_service_database_errors_are_sanitized_as_503() -> None:
    session = Mock(spec=Session)
    session.execute.side_effect = OperationalError("query", {}, RuntimeError("secret"))
    with pytest.raises(HTTPException) as failure:
        read_models.get_group_leaderboard(
            session, _current(ApplicationRole.ADMIN), uuid4()
        )
    assert getattr(failure.value, "status_code", None) == 503
    assert failure.value.detail == "Database is unavailable."


def test_automated_settlement_propagates_database_failure_for_safe_recovery() -> None:
    session = Mock(spec=Session)
    failure = OperationalError("query", {}, RuntimeError("connection lost"))
    session.scalar.side_effect = failure

    with pytest.raises(OperationalError) as raised:
        settle_challenge(session, None, uuid4(), automation_profile_id=uuid4())

    assert raised.value is failure
    session.rollback.assert_called_once()


def test_manual_settlement_database_error_contract_stays_sanitized() -> None:
    session = Mock(spec=Session)
    session.scalar.side_effect = OperationalError(
        "query", {}, RuntimeError("private database details")
    )

    with pytest.raises(HTTPException) as raised:
        settle_challenge(session, _current(ApplicationRole.ADMIN), uuid4())

    assert raised.value.status_code == 503
    assert raised.value.detail == "Database is unavailable."


def test_progress_contract_serializes_only_the_approved_fields() -> None:
    response = StudentProgressResponse(
        learning_group_id=uuid4(),
        student_id=uuid4(),
        display_name="Snapshot label",
        settled_challenges_count=2,
        answered_count=1,
        correct_count=1,
        incorrect_count=0,
        retracted_count=1,
        no_response_count=0,
        unanswered_count=1,
        answer_rate=50.0,
        correctness_rate=100.0,
        total_points=10,
        badge_counts=BadgeCounts(daily_star=1, maths_explorer=0),
    )
    data = response.model_dump(mode="json")
    assert (
        data["unanswered_count"] == data["retracted_count"] + data["no_response_count"]
    )
    assert "selected_question_option_id" not in data
    assert "provider_account_id" not in data
    assert "correctness" not in data
