"""Database-free API and validation tests for DC-45 class/student endpoints."""

from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.modules.classes import repository as class_repository
from app.modules.classes.models import AcademicClass
from app.modules.classes.routes import router as classes_router
from app.modules.students import repository as student_repository
from app.modules.students.models import Student
from app.modules.students.routes import router as students_router
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
)


def class_row(grade_level: int = 4, status_value: str = "active") -> AcademicClass:
    now = datetime.now(UTC)
    item = AcademicClass(id=uuid4(), grade_level=grade_level, description=None)
    item.status = status_value
    item.created_at = now
    item.updated_at = now
    return item


def student_row(
    *,
    display_name: str = "A Student",
    status_value: str = "active",
    user_profile_id=None,
) -> Student:
    now = datetime.now(UTC)
    item = Student(
        id=uuid4(),
        display_name=display_name,
        academic_class_id=uuid4(),
        user_profile_id=user_profile_id,
    )
    item.status = status_value
    item.created_at = now
    item.updated_at = now
    return item


def make_client(
    role: ApplicationRole,
    *,
    session: Mock | None = None,
    roles: frozenset[ApplicationRole] | None = None,
) -> tuple[TestClient, Mock]:
    database = session or Mock(spec=Session)
    current = ActiveUserProfile(
        profile=UserProfile(id=uuid4(), display_name="Staff"),
        roles=roles or frozenset({role}),
    )
    app = FastAPI()
    app.include_router(classes_router, prefix="/api/v1")
    app.include_router(students_router, prefix="/api/v1")
    app.dependency_overrides[get_active_profile] = lambda: current
    app.dependency_overrides[get_user_session] = lambda: database
    return TestClient(app), database


def integrity_error() -> IntegrityError:
    return IntegrityError("INSERT", {}, RuntimeError("private constraint"))


@pytest.mark.parametrize("role", [ApplicationRole.ADMIN, ApplicationRole.TEACHER])
def test_staff_can_retrieve_classes_and_students(
    monkeypatch: pytest.MonkeyPatch, role: ApplicationRole
) -> None:
    item = class_row()
    student = student_row()
    client, session = make_client(role)
    monkeypatch.setattr(class_repository, "list_classes", lambda _: [item])
    monkeypatch.setattr(class_repository, "get_class", lambda *_, **__: item)
    monkeypatch.setattr(student_repository, "list_students", lambda *_, **__: [student])
    monkeypatch.setattr(student_repository, "get_student", lambda *_, **__: student)

    classes = client.get("/api/v1/classes")
    one_class = client.get(f"/api/v1/classes/{item.id}")
    students = client.get("/api/v1/students")
    one_student = client.get(f"/api/v1/students/{student.id}")

    assert classes.status_code == one_class.status_code == 200
    assert students.status_code == one_student.status_code == 200
    assert set(one_class.json()) == {
        "id",
        "grade_level",
        "description",
        "status",
        "created_at",
        "updated_at",
    }
    assert set(one_student.json()) == {
        "id",
        "display_name",
        "academic_class_id",
        "user_profile_id",
        "status",
        "created_at",
        "updated_at",
    }
    session.commit.assert_not_called()


def test_teacher_cannot_mutate_classes_or_student_login_links() -> None:
    client, session = make_client(ApplicationRole.TEACHER)

    class_create = client.post("/api/v1/classes", json={"grade_level": 6})
    class_update = client.patch(
        f"/api/v1/classes/{uuid4()}", json={"status": "inactive"}
    )
    student_link = client.post(
        "/api/v1/students",
        json={
            "display_name": "Student",
            "academic_class_id": str(uuid4()),
            "user_profile_id": str(uuid4()),
        },
    )
    student_unlink = client.patch(
        f"/api/v1/students/{uuid4()}", json={"user_profile_id": None}
    )

    assert [
        class_create.status_code,
        class_update.status_code,
        student_link.status_code,
        student_unlink.status_code,
    ] == [403, 403, 403, 403]
    session.commit.assert_not_called()


@pytest.mark.parametrize("payload", [{"grade_level": 0}, {"grade_level": 13}])
def test_class_creation_rejects_invalid_grade(payload: dict[str, int]) -> None:
    client, session = make_client(ApplicationRole.ADMIN)
    response = client.post("/api/v1/classes", json=payload)
    assert response.status_code == 422
    session.commit.assert_not_called()


def test_admin_can_create_class_and_duplicate_grade_returns_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, session = make_client(ApplicationRole.ADMIN)

    def populate(item: AcademicClass) -> None:
        item.id = uuid4()
        item.created_at = datetime.now(UTC)
        item.updated_at = item.created_at

    session.add.side_effect = populate
    response = client.post(
        "/api/v1/classes",
        json={"grade_level": 8, "description": "  Optional note  "},
    )
    assert response.status_code == 201
    assert response.json()["grade_level"] == 8
    assert response.json()["description"] == "  Optional note  "

    session.commit.side_effect = integrity_error()
    duplicate = client.post("/api/v1/classes", json={"grade_level": 8})
    assert duplicate.status_code == 409
    assert "private constraint" not in duplicate.text
    session.rollback.assert_called_once()


def test_class_deactivation_is_blocked_while_active_students_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = class_row()
    client, session = make_client(ApplicationRole.ADMIN)
    get_class = Mock(return_value=item)
    monkeypatch.setattr(class_repository, "get_class", get_class)
    monkeypatch.setattr(class_repository, "count_active_students", lambda *_: 1)

    response = client.patch(f"/api/v1/classes/{item.id}", json={"status": "inactive"})

    assert response.status_code == 409
    session.commit.assert_not_called()
    get_class.assert_called_once_with(session, item.id, for_update=True)


def test_admin_can_update_class_and_deactivate_empty_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = class_row()
    client, session = make_client(ApplicationRole.ADMIN)
    monkeypatch.setattr(class_repository, "get_class", lambda *_, **__: item)
    monkeypatch.setattr(class_repository, "count_active_students", lambda *_: 0)
    monkeypatch.setattr(class_repository, "count_active_groups", lambda *_: 0)

    response = client.patch(
        f"/api/v1/classes/{item.id}",
        json={"grade_level": 9, "description": "New description", "status": "inactive"},
    )

    assert response.status_code == 200
    assert response.json()["grade_level"] == 9
    assert response.json()["description"] == "New description"
    assert response.json()["status"] == "inactive"
    session.commit.assert_called_once()


def test_admin_class_patch_duplicate_grade_returns_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = class_row()
    client, session = make_client(ApplicationRole.ADMIN)
    monkeypatch.setattr(class_repository, "get_class", lambda *_, **__: item)
    session.commit.side_effect = integrity_error()

    response = client.patch(f"/api/v1/classes/{item.id}", json={"grade_level": 5})

    assert response.status_code == 409
    assert "private constraint" not in response.text
    session.rollback.assert_called_once()


def test_class_missing_and_database_failure_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = make_client(ApplicationRole.ADMIN)
    monkeypatch.setattr(class_repository, "get_class", lambda *_, **__: None)
    assert client.get(f"/api/v1/classes/{uuid4()}").status_code == 404

    def fail(_session):
        raise OperationalError("SELECT", {}, RuntimeError("private database detail"))

    monkeypatch.setattr(class_repository, "list_classes", fail)
    response = client.get("/api/v1/classes")
    assert response.status_code == 503
    assert response.json() == {"detail": "Database is unavailable."}
    assert "private database detail" not in response.text


def test_student_filters_are_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = make_client(ApplicationRole.TEACHER)
    student = student_row()
    list_students = Mock(return_value=[student])
    monkeypatch.setattr(student_repository, "list_students", list_students)

    response = client.get(
        f"/api/v1/students?academic_class_id={student.academic_class_id}&status=inactive"
    )

    assert response.status_code == 200
    list_students.assert_called_once_with(
        next(iter(list_students.call_args.args)),
        class_id=student.academic_class_id,
        status="inactive",
    )


def test_student_create_trims_name_and_requires_active_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class_item = class_row()
    client, session = make_client(ApplicationRole.TEACHER)
    locked_classes = Mock(
        side_effect=lambda _session, ids: (
            {class_item.id: class_item} if class_item.id in ids else {}
        )
    )
    monkeypatch.setattr(student_repository, "lock_classes", locked_classes)

    def populate(item: Student) -> None:
        item.id = uuid4()
        item.status = "active"
        item.created_at = datetime.now(UTC)
        item.updated_at = item.created_at

    session.add.side_effect = populate
    response = client.post(
        "/api/v1/students",
        json={
            "display_name": "  New Student  ",
            "academic_class_id": str(class_item.id),
        },
    )
    assert response.status_code == 201
    assert response.json()["display_name"] == "New Student"
    assert response.json()["user_profile_id"] is None
    assert class_item.id in locked_classes.call_args.args[1]

    class_item.status = "inactive"
    invalid_class = client.post(
        "/api/v1/students",
        json={"display_name": "Another", "academic_class_id": str(class_item.id)},
    )
    assert invalid_class.status_code == 422

    monkeypatch.setattr(student_repository, "lock_classes", lambda *_: {})
    missing_class = client.post(
        "/api/v1/students",
        json={"display_name": "Missing class", "academic_class_id": str(uuid4())},
    )
    assert missing_class.status_code == 422


def test_admin_can_create_student_with_existing_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class_item = class_row()
    profile_id = uuid4()
    client, session = make_client(ApplicationRole.ADMIN)
    monkeypatch.setattr(
        student_repository,
        "lock_classes",
        lambda _session, ids: (
            {class_item.id: class_item} if class_item.id in ids else {}
        ),
    )
    monkeypatch.setattr(
        student_repository,
        "get_profile",
        lambda *_: UserProfile(id=profile_id, display_name="Private Profile Name"),
    )

    def populate(item: Student) -> None:
        item.id = uuid4()
        item.status = "active"
        item.created_at = datetime.now(UTC)
        item.updated_at = item.created_at

    session.add.side_effect = populate
    response = client.post(
        "/api/v1/students",
        json={
            "display_name": "Student Name",
            "academic_class_id": str(class_item.id),
            "user_profile_id": str(profile_id),
        },
    )

    assert response.status_code == 201
    assert response.json()["user_profile_id"] == str(profile_id)
    assert "Private Profile Name" not in response.text


def test_admin_cannot_link_missing_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class_item = class_row()
    client, session = make_client(ApplicationRole.ADMIN)
    monkeypatch.setattr(
        student_repository,
        "lock_classes",
        lambda _session, ids: (
            {class_item.id: class_item} if class_item.id in ids else {}
        ),
    )
    monkeypatch.setattr(student_repository, "get_profile", lambda *_: None)

    response = client.post(
        "/api/v1/students",
        json={
            "display_name": "Student",
            "academic_class_id": str(class_item.id),
            "user_profile_id": str(uuid4()),
        },
    )

    assert response.status_code == 422
    session.commit.assert_not_called()


@pytest.mark.parametrize("display_name", ["", "   ", "x" * 121])
def test_student_create_rejects_invalid_display_names(display_name: str) -> None:
    client, session = make_client(ApplicationRole.ADMIN)
    response = client.post(
        "/api/v1/students",
        json={"display_name": display_name, "academic_class_id": str(uuid4())},
    )
    assert response.status_code == 422
    session.commit.assert_not_called()


def test_duplicate_student_profile_link_returns_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class_item = class_row()
    profile_id = uuid4()
    client, session = make_client(ApplicationRole.ADMIN)
    monkeypatch.setattr(
        student_repository,
        "lock_classes",
        lambda _session, ids: (
            {class_item.id: class_item} if class_item.id in ids else {}
        ),
    )
    monkeypatch.setattr(
        student_repository,
        "get_profile",
        lambda *_: UserProfile(id=profile_id, display_name="Profile"),
    )
    session.commit.side_effect = integrity_error()

    response = client.post(
        "/api/v1/students",
        json={
            "display_name": "Linked",
            "academic_class_id": str(class_item.id),
            "user_profile_id": str(profile_id),
        },
    )

    assert response.status_code == 409
    assert "private constraint" not in response.text


def test_student_patch_supports_deactivation_and_admin_unlink(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student = student_row(user_profile_id=uuid4())
    client, session = make_client(ApplicationRole.ADMIN)
    monkeypatch.setattr(student_repository, "get_student", lambda *_, **__: student)
    monkeypatch.setattr(
        student_repository, "lock_active_groups_for_student", lambda *_: []
    )
    response = client.patch(
        f"/api/v1/students/{student.id}",
        json={"status": "inactive", "user_profile_id": None},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "inactive"
    assert response.json()["user_profile_id"] is None
    session.commit.assert_called_once()


def test_student_reassignment_requires_an_active_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student = student_row()
    target_class = class_row(status_value="inactive")
    client, session = make_client(ApplicationRole.TEACHER)
    monkeypatch.setattr(student_repository, "get_student", lambda *_, **__: student)
    monkeypatch.setattr(
        student_repository, "lock_active_groups_for_student", lambda *_: []
    )
    locked_classes = Mock(
        side_effect=lambda _session, ids: (
            {target_class.id: target_class} if target_class.id in ids else {}
        )
    )
    monkeypatch.setattr(student_repository, "lock_classes", locked_classes)

    response = client.patch(
        f"/api/v1/students/{student.id}",
        json={"academic_class_id": str(target_class.id)},
    )

    assert response.status_code == 422
    session.commit.assert_not_called()
    assert student.academic_class_id in locked_classes.call_args.args[1]
    assert target_class.id in locked_classes.call_args.args[1]


@pytest.mark.parametrize("class_status", [None, "inactive"])
def test_student_reactivation_requires_existing_active_class(
    monkeypatch: pytest.MonkeyPatch,
    class_status: str | None,
) -> None:
    student = student_row(status_value="inactive")
    class_item = (
        class_row(status_value=class_status) if class_status is not None else None
    )
    client, session = make_client(ApplicationRole.TEACHER)
    monkeypatch.setattr(student_repository, "get_student", lambda *_, **__: student)
    monkeypatch.setattr(
        student_repository, "lock_active_groups_for_student", lambda *_: []
    )
    locked_classes = Mock(
        return_value={class_item.id: class_item} if class_item is not None else {}
    )
    monkeypatch.setattr(student_repository, "lock_classes", locked_classes)

    response = client.patch(f"/api/v1/students/{student.id}", json={"status": "active"})

    assert response.status_code == 422
    assert locked_classes.call_args.args[1] == {student.academic_class_id}
    session.commit.assert_not_called()


def test_student_reactivation_succeeds_with_active_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student = student_row(status_value="inactive")
    class_item = AcademicClass(
        id=student.academic_class_id, grade_level=5, description=None
    )
    class_item.status = "active"
    client, session = make_client(ApplicationRole.TEACHER)
    monkeypatch.setattr(student_repository, "get_student", lambda *_, **__: student)
    monkeypatch.setattr(
        student_repository,
        "lock_classes",
        lambda _session, ids: (
            {class_item.id: class_item} if class_item.id in ids else {}
        ),
    )
    monkeypatch.setattr(
        student_repository, "lock_active_groups_for_student", lambda *_: []
    )

    response = client.patch(f"/api/v1/students/{student.id}", json={"status": "active"})

    assert response.status_code == 200
    assert response.json()["status"] == "active"
    session.commit.assert_called_once()


def test_relevant_repository_reads_use_postgresql_row_locks() -> None:
    class_session = Mock(spec=Session)
    class_repository.get_class(class_session, uuid4(), for_update=True)
    class_sql = str(
        class_session.scalar.call_args.args[0].compile(dialect=postgresql.dialect())
    )
    assert "FOR UPDATE" in class_sql

    student_session = Mock(spec=Session)
    student_session.scalars.return_value.all.return_value = []
    student_repository.lock_classes(student_session, {uuid4(), uuid4()})
    student_sql = str(
        student_session.scalars.call_args.args[0].compile(dialect=postgresql.dialect())
    )
    assert "ORDER BY academic_classes.id" in student_sql
    assert "FOR UPDATE" in student_sql

    student_repository.get_student(student_session, uuid4(), for_update=True)
    student_row_sql = str(
        student_session.scalar.call_args.args[0].compile(dialect=postgresql.dialect())
    )
    assert "FOR UPDATE" in student_row_sql

    student_repository.lock_active_groups_for_student(student_session, uuid4())
    group_sql = str(
        student_session.scalars.call_args.args[0].compile(dialect=postgresql.dialect())
    )
    assert "FOR UPDATE OF learning_groups" in group_sql


def test_class_deactivation_is_blocked_while_active_groups_reference_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = class_row()
    client, session = make_client(ApplicationRole.ADMIN)
    monkeypatch.setattr(class_repository, "get_class", lambda *_, **__: item)
    monkeypatch.setattr(class_repository, "count_active_students", lambda *_: 0)
    monkeypatch.setattr(class_repository, "count_active_groups", lambda *_: 1)

    response = client.patch(f"/api/v1/classes/{item.id}", json={"status": "inactive"})

    assert response.status_code == 409
    session.commit.assert_not_called()


def test_student_deactivation_and_reassignment_cannot_break_active_memberships(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student = student_row()
    group = Mock(academic_class_id=student.academic_class_id)
    target_class = class_row()
    client, session = make_client(ApplicationRole.TEACHER)
    monkeypatch.setattr(student_repository, "get_student", lambda *_, **__: student)
    monkeypatch.setattr(
        student_repository,
        "lock_active_groups_for_student",
        lambda *_: [group],
    )
    monkeypatch.setattr(
        student_repository,
        "lock_classes",
        lambda _, class_ids: (
            {target_class.id: target_class} if target_class.id in class_ids else {}
        ),
    )

    deactivation = client.patch(
        f"/api/v1/students/{student.id}", json={"status": "inactive"}
    )
    reassignment = client.patch(
        f"/api/v1/students/{student.id}",
        json={"academic_class_id": str(target_class.id)},
    )

    assert deactivation.status_code == reassignment.status_code == 409
    session.commit.assert_not_called()


def test_student_not_found_and_database_failure_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = make_client(ApplicationRole.TEACHER)
    monkeypatch.setattr(student_repository, "get_student", lambda *_, **__: None)
    assert client.get(f"/api/v1/students/{uuid4()}").status_code == 404

    def fail(_session, **_filters):
        raise OperationalError("SELECT", {}, RuntimeError("private student query"))

    monkeypatch.setattr(student_repository, "list_students", fail)
    response = client.get("/api/v1/students")
    assert response.status_code == 503
    assert response.json() == {"detail": "Database is unavailable."}
    assert "private student query" not in response.text


def test_mutation_database_failures_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class_client, class_session = make_client(ApplicationRole.ADMIN)
    class_session.commit.side_effect = OperationalError(
        "INSERT", {}, RuntimeError("private class write")
    )
    class_response = class_client.post("/api/v1/classes", json={"grade_level": 10})
    assert class_response.status_code == 503
    assert "private class write" not in class_response.text
    class_session.rollback.assert_called_once()

    student_client, student_session = make_client(ApplicationRole.ADMIN)
    class_item = class_row()
    monkeypatch.setattr(
        student_repository,
        "lock_classes",
        lambda _session, ids: (
            {class_item.id: class_item} if class_item.id in ids else {}
        ),
    )
    student_session.commit.side_effect = OperationalError(
        "INSERT", {}, RuntimeError("private student write")
    )
    student_response = student_client.post(
        "/api/v1/students",
        json={"display_name": "Student", "academic_class_id": str(class_item.id)},
    )
    assert student_response.status_code == 503
    assert "private student write" not in student_response.text
    student_session.rollback.assert_called_once()


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/api/v1/classes", {"grade_level": 3, "account_status": "active"}),
        (
            "/api/v1/students",
            {
                "display_name": "Valid",
                "academic_class_id": str(uuid4()),
                "roles": ["admin"],
            },
        ),
    ],
)
def test_create_endpoints_reject_unexpected_fields(
    path: str, payload: dict[str, object]
) -> None:
    client, _ = make_client(ApplicationRole.ADMIN)
    response = client.post(path, json=payload)
    assert response.status_code == 422


def test_active_profile_requirement_applies_to_class_and_student_routes() -> None:
    from app.modules.auth.dependencies import AuthenticatedUser, get_current_user

    for profile, account_status in (
        (None, None),
        (UserProfile(id=uuid4(), display_name="Suspended"), "suspended"),
        (UserProfile(id=uuid4(), display_name="Deactivated"), "deactivated"),
    ):
        session = Mock(spec=Session)
        session.get.return_value = profile
        session.scalars.return_value.all.return_value = []
        app = FastAPI()
        app.include_router(classes_router, prefix="/api/v1")
        app.include_router(students_router, prefix="/api/v1")
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            str(uuid4())
        )
        app.dependency_overrides[get_user_session] = lambda: session
        if profile is not None:
            profile.account_status = account_status
        client = TestClient(app)
        assert client.get("/api/v1/classes").status_code == 403
        assert client.get("/api/v1/students").status_code == 403
