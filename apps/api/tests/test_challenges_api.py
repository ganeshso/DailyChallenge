"""Database-free challenge schema, API routing, authorization, and safeguards."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.modules.challenges import repository, services
from app.modules.challenges.models import Challenge
from app.modules.challenges.routes import router as challenges_router
from app.modules.challenges.schemas import ChallengeCreate, ChallengeUpdate
from app.modules.challenges.timezones import resolve_closes_at
from app.modules.groups.models import LearningGroup
from app.modules.questions.models import Question
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
)


def profile(*roles: ApplicationRole, user_id=None) -> ActiveUserProfile:
    identity = user_id or uuid4()
    return ActiveUserProfile(
        profile=UserProfile(
            id=identity, display_name="Challenge staff", account_status="active"
        ),
        roles=frozenset(roles),
    )


def challenge_row(
    *, owner=None, status_value="draft"
) -> tuple[Challenge, LearningGroup]:
    now = datetime.now(UTC)
    zone = ZoneInfo("Asia/Kolkata")
    local_now = datetime.now(zone)
    local_close = local_now.replace(hour=23, minute=59, second=59, microsecond=0)
    group = LearningGroup(
        id=uuid4(),
        name="Math group",
        owner_user_profile_id=owner or uuid4(),
        academic_class_id=None,
        status="active",
        created_at=now,
        updated_at=now,
    )
    challenge = Challenge(
        id=uuid4(),
        learning_group_id=group.id,
        question_id=uuid4(),
        created_by_user_profile_id=owner or group.owner_user_profile_id,
        challenge_date=local_now.date(),
        time_zone="Asia/Kolkata",
        status=status_value,
        closes_at=local_close.astimezone(UTC),
        published_at=now if status_value in {"published", "closed"} else None,
        closed_at=now if status_value == "closed" else None,
        created_at=now,
        updated_at=now,
    )
    return challenge, group


def client_for(current: ActiveUserProfile | None) -> tuple[TestClient, Mock]:
    database = Mock()
    app = FastAPI()
    app.include_router(challenges_router, prefix="/api/v1")
    app.dependency_overrides[get_user_session] = lambda: database
    if current is not None:
        app.dependency_overrides[get_active_profile] = lambda: current
    return TestClient(app), database


def test_challenge_routes_are_registered_and_require_staff() -> None:
    client, _ = client_for(profile(ApplicationRole.TEACHER))
    paths = client.get("/openapi.json").json()["paths"]
    assert set(paths) >= {
        "/api/v1/challenges",
        "/api/v1/challenges/{challenge_id}",
        "/api/v1/challenges/{challenge_id}/publish",
        "/api/v1/challenges/{challenge_id}/close",
    }
    assert set(paths["/api/v1/challenges"]) == {"get", "post"}
    assert set(paths["/api/v1/challenges/{challenge_id}"]) == {"get", "patch"}

    denied, database = client_for(profile())
    assert denied.get("/api/v1/challenges").status_code == 403
    database.commit.assert_not_called()

    unauthenticated = FastAPI()
    unauthenticated.include_router(challenges_router, prefix="/api/v1")
    unauthenticated.dependency_overrides[get_user_session] = lambda: Mock()
    assert TestClient(unauthenticated).get("/api/v1/challenges").status_code == 401


def test_challenge_request_schemas_reject_mass_assignment() -> None:
    values = {
        "learning_group_id": str(uuid4()),
        "question_id": str(uuid4()),
        "challenge_date": "2026-12-23",
        "closes_at": "2026-12-23T10:00:00",
    }
    request = ChallengeCreate.model_validate(values)
    assert request.time_zone == "Asia/Kolkata"
    with pytest.raises(ValueError):
        ChallengeCreate.model_validate({**values, "status": "published"})
    with pytest.raises(ValueError):
        ChallengeUpdate.model_validate({"created_by_user_profile_id": str(uuid4())})
    with pytest.raises(ValueError):
        ChallengeUpdate.model_validate({"time_zone": None})
    with pytest.raises(ValueError):
        ChallengeUpdate.model_validate({})


def test_timezone_conversion_rejects_bad_ambiguous_and_nonexistent_times() -> None:
    local = datetime(2026, 12, 23, 10, 0)
    assert resolve_closes_at(local, "Asia/Kolkata") == datetime(
        2026, 12, 23, 4, 30, tzinfo=UTC
    )
    with pytest.raises(HTTPException, match="IANA"):
        resolve_closes_at(local, "Not/AZone")
    with pytest.raises(HTTPException, match="nonexistent"):
        resolve_closes_at(datetime(2024, 3, 10, 2, 30), "America/New_York")
    with pytest.raises(HTTPException, match="Ambiguous"):
        resolve_closes_at(datetime(2024, 11, 3, 1, 30), "America/New_York")
    early = resolve_closes_at(
        datetime.fromisoformat("2024-11-03T01:30:00-04:00"), "America/New_York"
    )
    late = resolve_closes_at(
        datetime.fromisoformat("2024-11-03T01:30:00-05:00"), "America/New_York"
    )
    assert late - early == timedelta(hours=1)


def test_challenge_deadline_must_match_local_date() -> None:
    zone = "Asia/Kolkata"
    challenge_day = date(2026, 12, 23)
    valid_deadline = datetime(2026, 12, 23, 18, 29, tzinfo=UTC)
    services._validate_challenge_day(challenge_day, valid_deadline, zone)
    with pytest.raises(HTTPException, match="challenge_date"):
        services._validate_challenge_day(
            challenge_day, datetime(2026, 12, 22, 18, 29, tzinfo=UTC), zone
        )


def test_list_challenges_applies_teacher_scope_in_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    list_rows = Mock(return_value=[])
    monkeypatch.setattr(repository, "list_challenges", list_rows)
    teacher = profile(ApplicationRole.TEACHER)
    services.list_challenges(
        Mock(),
        teacher,
        learning_group_id=None,
        status_value="draft",
        date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 31),
        limit=10,
        offset=20,
    )
    assert list_rows.call_args.kwargs["owner_id"] == teacher.profile.id
    assert list_rows.call_args.kwargs["limit"] == 10
    assert list_rows.call_args.kwargs["offset"] == 20

    admin = profile(ApplicationRole.ADMIN)
    services.list_challenges(
        Mock(),
        admin,
        learning_group_id=None,
        status_value=None,
        date_from=None,
        date_to=None,
        limit=50,
        offset=0,
    )
    assert list_rows.call_args.kwargs["owner_id"] is None


def test_publication_atomically_stages_snapshot_and_outbox_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge, group = challenge_row()
    question = Question(
        id=challenge.question_id,
        topic_id=uuid4(),
        academic_class_id=uuid4(),
        question_text="Approved?",
        difficulty="easy",
        status="published",
    )
    database = Mock()
    monkeypatch.setattr(repository, "get_challenge", lambda *args, **kwargs: challenge)
    monkeypatch.setattr(
        services, "_require_active_group", lambda *args, **kwargs: group
    )
    monkeypatch.setattr(
        services, "_require_published_question", lambda *args, **kwargs: question
    )
    monkeypatch.setattr(
        services,
        "_lock_publication_context",
        lambda *args, **kwargs: SimpleNamespace(
            challenge_group_id=challenge.learning_group_id,
            challenge_question_id=challenge.question_id,
            group=group,
            question=question,
            eligible_students=[object()],
            academic_class=object(),
        ),
    )
    monkeypatch.setattr(
        services.question_repository, "get_question", lambda *args, **kwargs: question
    )
    monkeypatch.setattr(services, "_require_compatible_class", lambda *args: None)
    snapshot = Mock()
    monkeypatch.setattr(services, "create_participant_snapshot", snapshot)
    monkeypatch.setattr(
        services.question_repository,
        "get_options",
        lambda *args, **kwargs: [
            SimpleNamespace(id=uuid4(), option_text="A", display_order=1),
            SimpleNamespace(id=uuid4(), option_text="B", display_order=2),
        ],
    )
    add_event = Mock()
    monkeypatch.setattr(services.outbox_repository, "add_event", add_event)

    result = services.publish_challenge(
        database, profile(ApplicationRole.ADMIN), challenge.id
    )

    assert result.status == "published"
    assert challenge.status == "published"
    snapshot.assert_called_once()
    add_event.assert_called_once()
    assert add_event.call_args.kwargs["event_type"] == "challenge_published"
    payload = add_event.call_args.kwargs["payload"]
    assert "explanation" not in payload
    assert all("is_correct" not in option for option in payload["options"])
    database.commit.assert_called_once()
    database.rollback.assert_not_called()


def test_publication_rejects_empty_eligibility_before_mutating_challenge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge, group = challenge_row()
    question = Question(
        id=challenge.question_id,
        topic_id=uuid4(),
        academic_class_id=uuid4(),
        question_text="Approved?",
        difficulty="easy",
        status="published",
    )
    database = Mock()
    monkeypatch.setattr(repository, "get_challenge", lambda *args, **kwargs: challenge)
    monkeypatch.setattr(
        services, "_require_active_group", lambda *args, **kwargs: group
    )
    monkeypatch.setattr(
        services, "_require_published_question", lambda *args, **kwargs: question
    )
    monkeypatch.setattr(
        services,
        "_lock_publication_context",
        lambda *args, **kwargs: SimpleNamespace(
            challenge_group_id=challenge.learning_group_id,
            challenge_question_id=challenge.question_id,
            group=group,
            question=question,
            eligible_students=[],
            academic_class=object(),
        ),
    )
    monkeypatch.setattr(
        services.question_repository, "get_question", lambda *args, **kwargs: question
    )
    monkeypatch.setattr(services, "_require_compatible_class", lambda *args: None)

    with pytest.raises(HTTPException) as error:
        services.publish_challenge(
            database, profile(ApplicationRole.ADMIN), challenge.id
        )
    assert error.value.status_code == 422
    assert challenge.status == "draft"
    database.commit.assert_not_called()


def test_repeat_close_returns_closed_challenge_without_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = uuid4()
    challenge, group = challenge_row(owner=owner, status_value="closed")
    database = Mock()
    monkeypatch.setattr(repository, "get_challenge", lambda *args, **kwargs: challenge)
    monkeypatch.setattr(repository, "get_group", lambda *args, **kwargs: group)
    response = services.close_challenge(
        database, profile(ApplicationRole.TEACHER, user_id=owner), challenge.id
    )
    assert response.status == "closed"
    database.commit.assert_not_called()
    database.execute.assert_not_called()
