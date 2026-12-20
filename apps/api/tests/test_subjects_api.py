"""Database-free DC-49 routes, validation, authorization, and service tests."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.modules.auth.dependencies import AuthenticatedUser, get_current_user
from app.modules.subjects import repository, services
from app.modules.subjects.models import Subject, Topic
from app.modules.subjects.routes import router as subjects_router
from app.modules.subjects.schemas import (
    SubjectCreate,
    SubjectUpdate,
    TopicCreate,
    TopicUpdate,
)
from app.modules.users import services as user_services
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
)


def profile(*roles: ApplicationRole) -> ActiveUserProfile:
    return ActiveUserProfile(
        profile=UserProfile(id=uuid4(), display_name="Staff"),
        roles=frozenset(roles),
    )


def subject_row(*, name: str = "Mathematics", status_value: str = "active") -> Subject:
    now = datetime.now(UTC)
    return Subject(
        id=uuid4(),
        name=name,
        description=None,
        status=status_value,
        created_at=now,
        updated_at=now,
    )


def topic_row(
    subject_id: UUID, *, name: str = "Division", status_value: str = "active"
) -> Topic:
    now = datetime.now(UTC)
    return Topic(
        id=uuid4(),
        subject_id=subject_id,
        name=name,
        description=None,
        display_order=1,
        status=status_value,
        created_at=now,
        updated_at=now,
    )


def client_for(
    current: ActiveUserProfile, session: Mock | None = None
) -> tuple[TestClient, Mock]:
    database = session or Mock(spec=Session)
    app = FastAPI()
    app.include_router(subjects_router, prefix="/api/v1")
    app.dependency_overrides[get_active_profile] = lambda: current
    app.dependency_overrides[get_user_session] = lambda: database
    return TestClient(app), database


def test_all_eight_catalog_routes_are_registered() -> None:
    client, _ = client_for(profile(ApplicationRole.ADMIN))
    paths = client.get("/openapi.json").json()["paths"]
    expected = {
        "/api/v1/subjects": {"get", "post"},
        "/api/v1/subjects/{subject_id}": {"get", "patch"},
        "/api/v1/topics": {"get", "post"},
        "/api/v1/topics/{topic_id}": {"get", "patch"},
    }
    assert {path: set(paths[path]) for path in expected} == expected


def test_admin_teacher_authorization_boundaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject = subject_row()
    topic = topic_row(subject.id)
    teacher, teacher_session = client_for(profile(ApplicationRole.TEACHER))
    admin, _ = client_for(profile(ApplicationRole.ADMIN))
    monkeypatch.setattr(services, "list_subjects", lambda _: [subject])
    monkeypatch.setattr(services, "get_subject", lambda *_: subject)
    monkeypatch.setattr(services, "create_subject", lambda *_: subject)
    monkeypatch.setattr(services, "update_subject", lambda *args: subject)
    monkeypatch.setattr(
        services, "create_topic", lambda *_: services._topic_response(topic, [])
    )
    monkeypatch.setattr(
        services, "update_topic", lambda *args: services._topic_response(topic, [])
    )

    assert teacher.get("/api/v1/subjects").status_code == 200
    assert teacher.post("/api/v1/subjects", json={"name": "Science"}).status_code == 403
    assert (
        teacher.patch(
            f"/api/v1/subjects/{subject.id}", json={"name": "Science"}
        ).status_code
        == 403
    )
    assert (
        teacher.post(
            "/api/v1/topics", json={"subject_id": str(subject.id), "name": "New"}
        ).status_code
        == 201
    )
    assert admin.post("/api/v1/subjects", json={"name": "Math"}).status_code == 201
    assert admin.get(f"/api/v1/subjects/{subject.id}").status_code == 200
    assert (
        admin.patch(
            f"/api/v1/subjects/{subject.id}", json={"name": "Science"}
        ).status_code
        == 200
    )
    assert (
        teacher.patch(
            f"/api/v1/topics/{topic.id}", json={"name": "Updated"}
        ).status_code
        == 200
    )
    assert teacher_session.commit.call_count == 0


def test_roleless_profile_is_forbidden() -> None:
    client, session = client_for(profile())
    assert client.get("/api/v1/subjects").status_code == 403
    session.commit.assert_not_called()


def test_unauthenticated_and_inactive_profiles_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    app.include_router(subjects_router, prefix="/api/v1")
    session = Mock(spec=Session)
    app.dependency_overrides[get_user_session] = lambda: session
    client = TestClient(app)
    assert client.get("/api/v1/subjects").status_code == 401

    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        user_id=str(uuid4())
    )
    suspended = UserProfile(
        id=uuid4(), display_name="Suspended", account_status="suspended"
    )
    monkeypatch.setattr(user_services, "get_user_profile", lambda *_: suspended)
    assert client.get("/api/v1/subjects").status_code == 403
    session.commit.assert_not_called()


def test_subject_and_topic_reads_return_explicit_fields_and_forward_filters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject = subject_row()
    topic = topic_row(subject.id)
    client, _ = client_for(profile(ApplicationRole.TEACHER))
    topic_list = Mock(return_value=[services._topic_response(topic, [uuid4()])])
    monkeypatch.setattr(services, "list_subjects", lambda _: [subject])
    monkeypatch.setattr(services, "get_subject", lambda *_: subject)
    monkeypatch.setattr(services, "list_topics", topic_list)
    monkeypatch.setattr(
        services, "get_topic", lambda *_: services._topic_response(topic, [])
    )

    assert set(client.get("/api/v1/subjects").json()[0]) == {
        "id",
        "name",
        "description",
        "status",
        "created_at",
        "updated_at",
    }
    assert set(client.get(f"/api/v1/topics/{topic.id}").json()) == {
        "id",
        "subject_id",
        "name",
        "description",
        "display_order",
        "status",
        "academic_class_ids",
        "created_at",
        "updated_at",
    }
    response = client.get(
        f"/api/v1/topics?subject_id={subject.id}&academic_class_id={uuid4()}&status=active"
    )
    assert response.status_code == 200
    topic_list.assert_called_once()
    assert topic_list.call_args.kwargs["subject_id"] == subject.id
    assert topic_list.call_args.kwargs["status_value"] == "active"


@pytest.mark.parametrize(
    "schema,payload",
    [
        (SubjectCreate, {"name": "  "}),
        (SubjectCreate, {"name": "x" * 101}),
        (SubjectCreate, {"name": "Science", "created_at": "2020-01-01T00:00:00Z"}),
        (SubjectUpdate, {}),
        (TopicCreate, {"subject_id": str(uuid4()), "name": "x" * 101}),
        (
            TopicCreate,
            {"subject_id": str(uuid4()), "name": "Good", "display_order": -1},
        ),
        (
            TopicCreate,
            {"subject_id": str(uuid4()), "name": "Good", "created_at": "today"},
        ),
        (TopicUpdate, {}),
        (TopicUpdate, {"academic_class_ids": None}),
    ],
)
def test_schemas_reject_invalid_and_unexpected_catalog_payloads(
    schema, payload
) -> None:
    with pytest.raises(ValueError):
        schema.model_validate(payload)


def test_names_are_trimmed_and_optional_patch_associations_are_distinguished() -> None:
    assert SubjectCreate(name="  Mathematics  ").name == "Mathematics"
    assert TopicCreate(subject_id=uuid4(), name=" Division ").name == "Division"
    assert "academic_class_ids" not in TopicUpdate(name="New name").model_fields_set
    assert TopicUpdate(academic_class_ids=[]).academic_class_ids == []
    repeated_class_id = uuid4()
    with pytest.raises(ValueError):
        TopicCreate(
            subject_id=uuid4(),
            name="Duplicate class association",
            academic_class_ids=[repeated_class_id, repeated_class_id],
        )


def test_repository_row_locks_refresh_orm_state_and_use_stable_order() -> None:
    session = Mock(spec=Session)
    session.scalar.return_value = None
    subject_id, topic_id = uuid4(), uuid4()

    repository.get_subject(session, subject_id, for_update=True)
    subject_statement = session.scalar.call_args.args[0]
    assert subject_statement._execution_options["populate_existing"] is True
    assert "FOR UPDATE" in str(subject_statement.compile(dialect=postgresql.dialect()))

    session.scalar.reset_mock()
    repository.get_topic(session, topic_id, for_update=True)
    topic_statement = session.scalar.call_args.args[0]
    assert topic_statement._execution_options["populate_existing"] is True
    assert "FOR UPDATE" in str(topic_statement.compile(dialect=postgresql.dialect()))

    session.scalars.return_value.all.return_value = []
    repository.lock_subjects(session, {topic_id, subject_id})
    subjects_statement = session.scalars.call_args.args[0]
    assert subjects_statement._execution_options["populate_existing"] is True
    assert "ORDER BY subjects.id" in str(
        subjects_statement.compile(dialect=postgresql.dialect())
    )


def test_subject_deactivation_and_active_topic_parent_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject = subject_row()
    session = Mock(spec=Session)
    monkeypatch.setattr(repository, "get_subject", lambda *_, **__: subject)
    monkeypatch.setattr(repository, "count_active_topics", lambda *_: 1)
    with pytest.raises(Exception) as error:
        services.update_subject(session, subject.id, SubjectUpdate(status="inactive"))
    assert getattr(error.value, "status_code", None) == 409
    session.commit.assert_not_called()

    inactive = subject_row(status_value="inactive")
    monkeypatch.setattr(repository, "lock_subjects", lambda *_: {inactive.id: inactive})
    with pytest.raises(Exception) as topic_error:
        services.create_topic(
            session, TopicCreate(subject_id=inactive.id, name="New active topic")
        )
    assert getattr(topic_error.value, "status_code", None) == 409
    session.commit.assert_not_called()


def test_duplicate_subject_and_database_errors_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Mock(spec=Session)
    duplicate = IntegrityError(
        "INSERT",
        {},
        SimpleNamespace(diag=SimpleNamespace(constraint_name="uq_subjects_name_lower")),
    )
    session.commit.side_effect = duplicate
    with pytest.raises(Exception) as conflict:
        services.create_subject(session, SubjectCreate(name="Science"))
    assert getattr(conflict.value, "status_code", None) == 409
    assert "constraint" not in str(conflict.value.detail).lower()

    def fail(_session):
        raise OperationalError("SELECT", {}, RuntimeError("private database details"))

    monkeypatch.setattr(repository, "list_subjects", fail)
    with pytest.raises(Exception) as unavailable:
        services.list_subjects(session)
    assert getattr(unavailable.value, "status_code", None) == 503
    assert "private database details" not in str(unavailable.value)


def test_topic_duplicate_conflict_is_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    subject = subject_row()
    session = Mock(spec=Session)
    session.add.side_effect = lambda item: setattr(item, "id", uuid4())
    session.commit.side_effect = IntegrityError(
        "INSERT",
        {},
        SimpleNamespace(
            diag=SimpleNamespace(constraint_name="uq_topics_subject_name_lower")
        ),
    )
    monkeypatch.setattr(repository, "lock_subjects", lambda *_: {subject.id: subject})
    monkeypatch.setattr(repository, "lock_classes", lambda *_: {})
    monkeypatch.setattr(repository, "replace_topic_classes", lambda *args: None)

    with pytest.raises(Exception) as conflict:
        services.create_topic(
            session, TopicCreate(subject_id=subject.id, name="Division")
        )
    assert getattr(conflict.value, "status_code", None) == 409
    assert "constraint" not in str(conflict.value.detail).lower()
