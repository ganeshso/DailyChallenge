"""Focused validation for authorized challenge publication schedules."""

from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.db.model_registry import metadata
from app.modules.challenges import scheduling
from app.modules.challenges import services as challenge_services
from app.modules.challenges.models import Challenge
from app.modules.challenges.routes import router as challenges_router
from app.modules.challenges.schedule_models import (
    ChallengePublicationSchedule,
    ChallengeScheduleAuthorizationEvent,
)
from app.modules.challenges.schedule_schemas import (
    PublicationScheduleCreate,
    PublicationScheduleReapproval,
    PublicationScheduleUpdate,
)
from app.modules.challenges.timezones import resolve_closes_at
from app.modules.questions.models import Question
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
)


def staff(role: ApplicationRole = ApplicationRole.ADMIN) -> ActiveUserProfile:
    return ActiveUserProfile(
        profile=UserProfile(id=uuid4(), display_name="Staff", account_status="active"),
        roles=frozenset({role}),
    )


def test_schedule_routes_are_staff_protected_and_expose_lifecycle_operations() -> None:
    database = Mock()
    app = FastAPI()
    app.include_router(challenges_router, prefix="/api/v1")
    app.dependency_overrides[get_user_session] = lambda: database
    app.dependency_overrides[get_active_profile] = lambda: staff(
        ApplicationRole.TEACHER
    )
    paths = TestClient(app).get("/openapi.json").json()["paths"]
    schedule = "/api/v1/challenges/{challenge_id}/publication-schedule"
    assert set(paths[schedule]) == {"get", "post", "patch"}
    assert set(paths) >= {
        f"{schedule}/reapprove",
        f"{schedule}/pause",
        f"{schedule}/resume",
        f"{schedule}/cancel",
        f"{schedule}/revoke-automation",
    }


def test_schedule_defaults_and_client_identity_fields_are_not_accepted() -> None:
    schedule = PublicationScheduleCreate()
    assert schedule.local_publication_time == time(17, 0)
    assert schedule.time_zone == "Asia/Kolkata"
    assert schedule.missed_publication_grace_minutes == 15
    assert schedule.authorize_automation is False
    with pytest.raises(ValueError):
        PublicationScheduleCreate.model_validate(
            {"approved_by_user_profile_id": str(uuid4())}
        )
    with pytest.raises(ValueError):
        PublicationScheduleUpdate.model_validate({"status": "published"})
    with pytest.raises(ValueError):
        PublicationScheduleCreate(
            local_publication_time=time(17, 0, tzinfo=ZoneInfo("UTC"))
        )


def test_schedule_time_conversion_rejects_ambiguous_and_nonexistent_wall_times() -> (
    None
):
    assert resolve_closes_at(datetime(2026, 12, 30, 17, 0), "Asia/Kolkata") == datetime(
        2026, 12, 30, 11, 30, tzinfo=UTC
    )
    with pytest.raises(HTTPException, match="nonexistent"):
        resolve_closes_at(datetime(2024, 3, 10, 2, 30), "America/New_York")
    with pytest.raises(HTTPException, match="Ambiguous"):
        resolve_closes_at(datetime(2024, 11, 3, 1, 30), "America/New_York")


def test_missed_schedule_boundary_and_local_date_expiry() -> None:
    scheduled_for = datetime(2026, 12, 30, 11, 30, tzinfo=UTC)
    schedule = SimpleNamespace(
        scheduled_for=scheduled_for,
        missed_publication_grace_minutes=15,
        time_zone="Asia/Kolkata",
    )
    challenge = SimpleNamespace(challenge_date=date(2026, 12, 30))
    assert not scheduling._schedule_expired(
        schedule, challenge, scheduled_for + timedelta(minutes=15)
    )
    assert scheduling._schedule_expired(
        schedule, challenge, scheduled_for + timedelta(minutes=15, microseconds=1)
    )
    assert scheduling._schedule_expired(
        schedule, challenge, datetime(2026, 12, 30, 18, 31, tzinfo=UTC)
    )


def test_schedule_model_has_one_per_challenge_and_security_constraints() -> None:
    table = metadata.tables["challenge_publication_schedules"]
    assert table.primary_key.columns.keys() == ["challenge_id"]
    assert {constraint.name for constraint in table.constraints} >= {
        "fk_challenge_publication_schedules_challenge",
        "fk_challenge_publication_schedules_approver",
        "fk_challenge_publication_schedules_grantor",
        "ck_challenge_publication_schedules_status",
        "ck_challenge_publication_schedules_snapshot",
        "ck_challenge_publication_schedules_grant_provenance",
    }
    assert "ix_challenge_publication_schedules_due" in {
        index.name for index in table.indexes
    }
    audit_table = metadata.tables["challenge_schedule_authorization_events"]
    assert {constraint.name for constraint in audit_table.constraints} >= {
        "fk_challenge_schedule_authorization_events_schedule",
        "fk_challenge_schedule_authorization_events_actor",
        "ck_challenge_schedule_authorization_events_action",
        "ck_challenge_schedule_authorization_events_snapshot",
    }
    assert ChallengeScheduleAuthorizationEvent.__tablename__ == (
        "challenge_schedule_authorization_events"
    )


def _publication_objects() -> tuple[Challenge, ChallengePublicationSchedule, object]:
    zone = ZoneInfo("Asia/Kolkata")
    now = datetime.now(UTC)
    challenge_id, group_id, question_id, profile_id = (uuid4() for _ in range(4))
    challenge_date = now.astimezone(zone).date()
    challenge = Challenge(
        id=challenge_id,
        learning_group_id=group_id,
        question_id=question_id,
        created_by_user_profile_id=profile_id,
        challenge_date=challenge_date,
        time_zone="Asia/Kolkata",
        status="draft",
        lifecycle_policy_version="legacy-current-v1",
        closes_at=datetime.combine(challenge_date, time(23, 59), zone).astimezone(UTC),
        created_at=now,
        updated_at=now,
    )
    schedule = ChallengePublicationSchedule(
        challenge_id=challenge_id,
        scheduled_for=now - timedelta(minutes=1),
        local_publication_time=time(17),
        time_zone="Asia/Kolkata",
        missed_publication_grace_minutes=15,
        status="scheduled",
        version=5,
        approved_version=5,
        approved_resource_snapshot=challenge_services._publication_resource_snapshot(
            challenge
        ),
        approved_by_user_profile_id=profile_id,
        approved_at=now,
        automation_authorized_by_user_profile_id=profile_id,
        automation_authorized_at=now,
        automation_authorized_version=5,
        created_at=now,
        updated_at=now,
    )
    question = Question(
        id=question_id,
        topic_id=uuid4(),
        academic_class_id=uuid4(),
        question_text="Approved prompt",
        difficulty="easy",
        status="published",
    )
    return challenge, schedule, question


def test_scheduled_publication_consumes_schedule_with_existing_atomic_stages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge, schedule, question = _publication_objects()
    group = SimpleNamespace(id=challenge.learning_group_id)
    mapping = SimpleNamespace(id=uuid4(), telegram_chat_id=-123456)
    context = SimpleNamespace(
        challenge_group_id=challenge.learning_group_id,
        challenge_question_id=challenge.question_id,
        group=group,
        question=question,
        eligible_students=(object(),),
        academic_class=object(),
        telegram_mapping=mapping,
    )
    session = Mock()
    session.scalar.return_value = schedule
    monkeypatch.setattr(
        challenge_services,
        "_lock_publication_authorizations",
        lambda _session, profile_ids: {
            profile_id: ("active", frozenset({ApplicationRole.ADMIN}))
            for profile_id in profile_ids
        },
    )
    monkeypatch.setattr(
        challenge_services.repository,
        "get_challenge",
        lambda *args, **kwargs: challenge,
    )
    monkeypatch.setattr(
        challenge_services,
        "_lock_publication_context",
        lambda *args, **kwargs: context,
    )
    monkeypatch.setattr(
        challenge_services, "_require_automation_group_access", lambda *args: None
    )
    monkeypatch.setattr(
        challenge_services, "_require_compatible_class", lambda *args: None
    )
    monkeypatch.setattr(
        challenge_services.question_repository,
        "get_options",
        lambda *args, **kwargs: [
            SimpleNamespace(id=uuid4(), option_text="A", display_order=1),
            SimpleNamespace(id=uuid4(), option_text="B", display_order=2),
        ],
    )
    snapshot = Mock()
    outbox = Mock()
    monkeypatch.setattr(challenge_services, "create_participant_snapshot", snapshot)
    monkeypatch.setattr(challenge_services.outbox_repository, "add_event", outbox)
    monkeypatch.setattr(
        challenge_services,
        "_response",
        lambda value: SimpleNamespace(status=value.status),
    )

    result = challenge_services.publish_scheduled_challenge(
        session,
        challenge_id=challenge.id,
        expected_schedule_version=5,
        automation_profile_id=schedule.approved_by_user_profile_id,
        mapping_id=mapping.id,
        telegram_chat_id=mapping.telegram_chat_id,
        mapping_updated_at=datetime.now(UTC),
    )

    assert result.status == "published"
    assert schedule.status == "published"
    snapshot.assert_called_once()
    outbox.assert_called_once()
    session.commit.assert_called_once()
    session.rollback.assert_not_called()


def test_scheduled_publication_rejects_stale_schedule_without_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge, schedule, question = _publication_objects()
    schedule.version = 6
    context = SimpleNamespace(
        challenge_group_id=challenge.learning_group_id,
        challenge_question_id=challenge.question_id,
        group=SimpleNamespace(id=challenge.learning_group_id),
        question=question,
        eligible_students=(object(),),
        academic_class=object(),
        telegram_mapping=object(),
    )
    session = Mock()
    session.scalar.return_value = schedule
    monkeypatch.setattr(
        challenge_services,
        "_lock_publication_authorizations",
        lambda _session, profile_ids: {
            profile_id: ("active", frozenset({ApplicationRole.ADMIN}))
            for profile_id in profile_ids
        },
    )
    monkeypatch.setattr(
        challenge_services.repository,
        "get_challenge",
        lambda *args, **kwargs: challenge,
    )
    monkeypatch.setattr(
        challenge_services,
        "_lock_publication_context",
        lambda *args, **kwargs: context,
    )

    with pytest.raises(HTTPException, match="stale or inactive"):
        challenge_services.publish_scheduled_challenge(
            session,
            challenge_id=challenge.id,
            expected_schedule_version=5,
            automation_profile_id=schedule.approved_by_user_profile_id,
            mapping_id=uuid4(),
            telegram_chat_id=-123,
            mapping_updated_at=datetime.now(UTC),
        )
    assert challenge.status == "draft"
    session.commit.assert_not_called()
    session.rollback.assert_called_once()


@pytest.mark.parametrize(
    ("has_grant", "authorized_version", "revoked"),
    [
        (False, None, False),
        (True, 5, True),
        (True, 4, False),
    ],
    ids=["missing-grant", "revoked-grant", "old-version-grant"],
)
def test_scheduled_publication_rejects_missing_revoked_or_stale_grant(
    monkeypatch: pytest.MonkeyPatch,
    has_grant: bool,
    authorized_version: int | None,
    revoked: bool,
) -> None:
    challenge, schedule, question = _publication_objects()
    grantor = schedule.approved_by_user_profile_id
    schedule.automation_authorized_by_user_profile_id = grantor if has_grant else None
    schedule.automation_authorized_at = datetime.now(UTC) if has_grant else None
    schedule.automation_authorized_version = authorized_version
    schedule.automation_revoked_at = datetime.now(UTC) if revoked else None
    context = SimpleNamespace(
        challenge_group_id=challenge.learning_group_id,
        challenge_question_id=challenge.question_id,
        group=SimpleNamespace(id=challenge.learning_group_id),
        question=question,
        eligible_students=(object(),),
        academic_class=object(),
        telegram_mapping=object(),
    )
    session = Mock()
    session.scalar.return_value = schedule
    monkeypatch.setattr(
        challenge_services,
        "_lock_publication_authorizations",
        lambda _session, profile_ids: {
            profile_id: ("active", frozenset({ApplicationRole.ADMIN}))
            for profile_id in profile_ids
        },
    )
    monkeypatch.setattr(
        challenge_services.repository,
        "get_challenge",
        lambda *args, **kwargs: challenge,
    )
    monkeypatch.setattr(
        challenge_services,
        "_lock_publication_context",
        lambda *args, **kwargs: context,
    )

    with pytest.raises(HTTPException, match="stale or inactive"):
        challenge_services.publish_scheduled_challenge(
            session,
            challenge_id=challenge.id,
            expected_schedule_version=5,
            automation_profile_id=grantor,
            mapping_id=uuid4(),
            telegram_chat_id=-123,
            mapping_updated_at=datetime.now(UTC),
        )

    session.commit.assert_not_called()
    session.rollback.assert_called_once()


def test_state_lock_rejects_group_reassignment_after_locking_original_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge_id, original_group_id, moved_group_id = uuid4(), uuid4(), uuid4()
    source = SimpleNamespace(learning_group_id=original_group_id)
    refreshed = SimpleNamespace(learning_group_id=moved_group_id)
    locked_groups: list[object] = []
    monkeypatch.setattr(
        scheduling.repository,
        "get_challenge",
        lambda *args, **kwargs: source if not kwargs.get("for_update") else refreshed,
    )
    monkeypatch.setattr(
        scheduling.repository,
        "get_group",
        lambda _session, group_id, **kwargs: (
            locked_groups.append(group_id)
            or SimpleNamespace(id=group_id, owner_user_profile_id=uuid4())
        ),
    )
    monkeypatch.setattr(scheduling, "_require_group_access", lambda *args: None)

    with pytest.raises(HTTPException, match="Challenge changed"):
        scheduling._locked_challenge_for_state(Mock(), staff(), challenge_id)

    assert locked_groups == [original_group_id]


def test_schedule_creation_records_explicit_authorization_and_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge, _, _ = _publication_objects()
    challenge.challenge_date += timedelta(days=1)
    session = Mock()
    session.get.return_value = None
    now = datetime.now(UTC)
    session.refresh.side_effect = lambda row: (
        setattr(row, "created_at", now),
        setattr(row, "updated_at", now),
    )
    monkeypatch.setattr(
        scheduling,
        "_locked_challenge_context",
        lambda *args, **kwargs: challenge,
    )
    created = []
    session.add.side_effect = created.append
    current = staff(ApplicationRole.TEACHER)

    response = scheduling.create_schedule(
        session,
        current,
        challenge.id,
        PublicationScheduleCreate(authorize_automation=True),
    )

    schedule = created[0]
    assert response.status == "scheduled"
    assert schedule.local_publication_time == time(17)
    assert schedule.time_zone == "Asia/Kolkata"
    assert schedule.missed_publication_grace_minutes == 15
    assert schedule.version == schedule.approved_version == 1
    assert schedule.approved_by_user_profile_id == current.profile.id
    assert schedule.automation_authorized_by_user_profile_id == current.profile.id
    assert schedule.automation_authorized_at is not None
    session.commit.assert_called_once()


def test_schedule_modification_invalidates_then_reapproval_versions_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge, schedule, _ = _publication_objects()
    challenge.challenge_date += timedelta(days=1)
    schedule.scheduled_for += timedelta(days=1)
    schedule.automation_authorized_by_user_profile_id = uuid4()
    schedule.automation_authorized_at = datetime.now(UTC)
    session = Mock()
    monkeypatch.setattr(
        scheduling,
        "_locked_challenge_for_state",
        lambda *args, **kwargs: challenge,
    )
    monkeypatch.setattr(
        scheduling,
        "_locked_challenge_context",
        lambda *args, **kwargs: challenge,
    )
    monkeypatch.setattr(
        scheduling, "_locked_schedule", lambda *args, **kwargs: schedule
    )
    current = staff(ApplicationRole.TEACHER)

    scheduling.update_schedule(
        session,
        current,
        challenge.id,
        PublicationScheduleUpdate(missed_publication_grace_minutes=10),
    )
    assert schedule.version == 6
    assert schedule.approved_version == 5
    assert schedule.status == "needs_reapproval"
    assert schedule.automation_revoked_at is not None

    response = scheduling.reapprove_schedule(
        session,
        current,
        challenge.id,
        PublicationScheduleReapproval(authorize_automation=True),
    )
    assert response.status == "scheduled"
    assert schedule.approved_version == schedule.version == 6
    assert schedule.approved_by_user_profile_id == current.profile.id
    assert schedule.automation_authorized_by_user_profile_id == current.profile.id
    assert schedule.automation_revoked_at is None


def test_schedule_pause_resume_cancel_and_reapproval_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge, schedule, _ = _publication_objects()
    challenge.challenge_date += timedelta(days=1)
    schedule.scheduled_for += timedelta(days=1)
    schedule.automation_authorized_by_user_profile_id = uuid4()
    schedule.automation_authorized_at = datetime.now(UTC)
    session = Mock()
    monkeypatch.setattr(
        scheduling,
        "_locked_challenge_for_state",
        lambda *args, **kwargs: challenge,
    )
    monkeypatch.setattr(
        scheduling, "_locked_schedule", lambda *args, **kwargs: schedule
    )
    current = staff(ApplicationRole.ADMIN)

    scheduling.pause_schedule(session, current, challenge.id)
    assert schedule.status == "paused"
    scheduling.resume_schedule(session, current, challenge.id)
    assert schedule.status == "scheduled"
    scheduling.cancel_schedule(session, current, challenge.id)
    assert schedule.status == "cancelled"
    assert challenge.status == "draft"
    assert schedule.automation_revoked_at is not None
    assert session.commit.call_count == 3
