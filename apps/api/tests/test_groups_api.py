"""Database-free authorization and lifecycle tests for DC-47 group APIs."""

from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.modules.groups import repository
from app.modules.groups.models import GroupMembership, LearningGroup
from app.modules.groups.routes import router as groups_router
from app.modules.groups.schemas import LearningGroupCreate, LearningGroupUpdate
from app.modules.groups.services import (
    add_member,
    create_group,
    list_groups,
    list_members,
    remove_member,
    update_group,
)
from app.modules.students.models import Student
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
)


def active_profile(
    role: ApplicationRole = ApplicationRole.TEACHER,
    *,
    profile_id=None,
    roles: frozenset[ApplicationRole] | None = None,
) -> ActiveUserProfile:
    return ActiveUserProfile(
        profile=UserProfile(id=profile_id or uuid4(), display_name="Staff"),
        roles=roles if roles is not None else frozenset({role}),
    )


def group_row(
    owner_id=None, *, class_id=None, status_value: str = "active"
) -> LearningGroup:
    now = datetime.now(UTC)
    item = LearningGroup(
        id=uuid4(),
        name="Math Group",
        owner_user_profile_id=owner_id or uuid4(),
        academic_class_id=class_id,
        status=status_value,
        created_at=now,
        updated_at=now,
    )
    return item


def student_row(*, class_id=None, status_value="active") -> Student:
    now = datetime.now(UTC)
    item = Student(
        id=uuid4(),
        display_name="Student One",
        academic_class_id=class_id or uuid4(),
        status=status_value,
        created_at=now,
        updated_at=now,
    )
    return item


def membership_row(group: LearningGroup, student: Student) -> GroupMembership:
    now = datetime.now(UTC)
    return GroupMembership(
        id=uuid4(),
        learning_group_id=group.id,
        student_id=student.id,
        status="active",
        joined_at=now,
        deactivated_at=None,
        created_at=now,
        updated_at=now,
    )


def make_client(
    current: ActiveUserProfile, session: Mock | None = None
) -> tuple[TestClient, Mock]:
    database = session or Mock(spec=Session)
    application = FastAPI()
    application.include_router(groups_router, prefix="/api/v1")
    application.dependency_overrides[get_active_profile] = lambda: current
    application.dependency_overrides[get_user_session] = lambda: database
    return TestClient(application), database


def test_teacher_group_list_is_owner_scoped_and_admin_list_is_global(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = active_profile()
    admin = active_profile(ApplicationRole.ADMIN)
    calls = []
    monkeypatch.setattr(
        repository, "list_groups", lambda _, **kw: calls.append(kw) or []
    )

    list_groups(Mock(spec=Session), teacher)
    list_groups(Mock(spec=Session), admin)

    assert calls == [{"owner_id": teacher.profile.id}, {"owner_id": None}]


def test_teacher_cannot_read_or_update_another_teachers_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = active_profile()
    group = group_row(owner_id=uuid4())
    client, session = make_client(teacher)
    monkeypatch.setattr(repository, "get_group", lambda *_, **__: group)

    read = client.get(f"/api/v1/groups/{group.id}")
    update = client.patch(f"/api/v1/groups/{group.id}", json={"name": "Changed"})

    assert read.status_code == update.status_code == 404
    session.commit.assert_not_called()


def test_admin_can_read_another_teachers_group(monkeypatch: pytest.MonkeyPatch) -> None:
    admin = active_profile(ApplicationRole.ADMIN)
    group = group_row()
    client, session = make_client(admin)
    monkeypatch.setattr(repository, "get_group", lambda *_, **__: group)
    monkeypatch.setattr(repository, "active_memberships_for_group", lambda *_: [])

    response = client.get(f"/api/v1/groups/{group.id}")

    assert response.status_code == 200
    assert set(response.json()) == {
        "id",
        "name",
        "academic_class_id",
        "status",
        "created_at",
        "updated_at",
    }
    assert "owner_user_profile_id" not in response.json()

    updated = client.patch(f"/api/v1/groups/{group.id}", json={"name": "Admin update"})
    assert updated.status_code == 200
    assert updated.json()["name"] == "Admin update"
    session.commit.assert_called_once()


def test_profile_without_a_stored_staff_role_cannot_use_group_routes() -> None:
    current = active_profile(roles=frozenset())
    client, _ = make_client(current)

    response = client.get("/api/v1/groups")

    assert response.status_code == 403


def test_group_request_normalizes_name_and_rejects_owner_and_audit_fields() -> None:
    assert LearningGroupCreate(name="  Maths  ").name == "Maths"
    for payload in (
        {"name": "   "},
        {"name": "x" * 121},
        {"name": "Good", "owner_user_profile_id": str(uuid4())},
        {"name": "Good", "created_at": "2020-01-01T00:00:00Z"},
    ):
        with pytest.raises(ValueError):
            LearningGroupCreate.model_validate(payload)
    with pytest.raises(ValueError):
        LearningGroupUpdate.model_validate({})


def test_create_derives_owner_and_supports_class_and_mixed_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = active_profile()
    session = Mock(spec=Session)
    session.add.side_effect = lambda item: setattr(item, "id", uuid4())
    class_id = uuid4()
    active_class = Mock(status="active")
    calls = []
    monkeypatch.setattr(
        repository,
        "get_class",
        lambda _, value, **kw: calls.append((value, kw)) or active_class,
    )

    classified = create_group(
        session,
        teacher,
        LearningGroupCreate(name="  Class Group  ", academic_class_id=class_id),
    )
    mixed = create_group(session, teacher, LearningGroupCreate(name="Mixed Grades"))

    assert classified.owner_user_profile_id == teacher.profile.id
    assert classified.name == "Class Group"
    assert classified.academic_class_id == class_id
    assert mixed.academic_class_id is None
    assert len(calls) == 1 and calls[0][1] == {"for_update": True}
    assert session.commit.call_count == 2


@pytest.mark.parametrize(
    "status_value, class_status",
    [("active", "inactive"), ("active", None)],
)
def test_active_class_specific_group_requires_active_class(
    monkeypatch: pytest.MonkeyPatch, status_value, class_status
) -> None:
    session = Mock(spec=Session)
    monkeypatch.setattr(
        repository,
        "get_class",
        lambda *_, **__: None if class_status is None else Mock(status=class_status),
    )
    with pytest.raises(Exception) as error:
        create_group(
            session,
            active_profile(),
            LearningGroupCreate(
                name="Class Group", academic_class_id=uuid4(), status=status_value
            ),
        )
    assert getattr(error.value, "status_code", None) == 422
    session.add.assert_not_called()


def test_group_deactivation_and_class_change_cannot_invalidate_members(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = active_profile()
    old_class_id, new_class_id = uuid4(), uuid4()
    group = group_row(owner_id=teacher.profile.id, class_id=old_class_id)
    student = student_row(class_id=old_class_id)
    session = Mock(spec=Session)
    monkeypatch.setattr(repository, "get_group", lambda *_, **__: group)
    monkeypatch.setattr(repository, "get_class", lambda *_, **__: Mock(status="active"))
    monkeypatch.setattr(
        repository,
        "active_memberships_for_group",
        lambda *_: [(membership_row(group, student), student)],
    )

    for data in (
        LearningGroupUpdate(status="inactive"),
        LearningGroupUpdate(academic_class_id=new_class_id),
    ):
        with pytest.raises(Exception) as error:
            update_group(session, teacher, group.id, data)
        assert getattr(error.value, "status_code", None) == 409
    session.commit.assert_not_called()


def test_teacher_can_update_an_owned_group(monkeypatch: pytest.MonkeyPatch) -> None:
    teacher = active_profile()
    group = group_row(owner_id=teacher.profile.id)
    session = Mock(spec=Session)
    client, session = make_client(teacher, session)
    monkeypatch.setattr(repository, "get_group", lambda *_, **__: group)
    monkeypatch.setattr(repository, "active_memberships_for_group", lambda *_: [])

    response = client.patch(f"/api/v1/groups/{group.id}", json={"name": "  Updated  "})

    assert response.status_code == 200
    assert response.json()["name"] == "Updated"
    session.commit.assert_called_once()


def test_add_member_checks_active_group_student_class_and_duplicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = active_profile()
    class_id = uuid4()
    group = group_row(owner_id=teacher.profile.id, class_id=class_id)
    student = student_row(class_id=class_id)
    session = Mock(spec=Session)

    def populate_membership(item):
        item.id = uuid4()
        now = datetime.now(UTC)
        item.joined_at = now
        item.created_at = now
        item.updated_at = now

    session.add.side_effect = populate_membership
    session.refresh.side_effect = lambda item: (
        setattr(item, "deactivated_at", datetime.now(UTC))
        if item.status == "inactive"
        else None
    )
    get_group = Mock(return_value=group)
    get_student = Mock(return_value=student)
    monkeypatch.setattr(repository, "get_group", get_group)
    monkeypatch.setattr(repository, "get_student", get_student)
    monkeypatch.setattr(repository, "get_class", lambda *_, **__: Mock(status="active"))
    monkeypatch.setattr(repository, "active_membership", lambda *_, **__: None)

    result = add_member(session, teacher, group.id, student.id)

    assert result.student_id == student.id
    assert get_student.call_args.kwargs == {"for_update": True}
    session.commit.assert_called_once()


def test_mixed_grade_group_accepts_an_active_student_without_class_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = active_profile()
    group = group_row(owner_id=teacher.profile.id, class_id=None)
    student = student_row()
    session = Mock(spec=Session)

    def populate(item):
        item.id = uuid4()
        now = datetime.now(UTC)
        item.joined_at = now
        item.created_at = now
        item.updated_at = now

    session.add.side_effect = populate
    monkeypatch.setattr(repository, "get_group", lambda *_, **__: group)
    monkeypatch.setattr(repository, "get_student", lambda *_, **__: student)
    monkeypatch.setattr(repository, "active_membership", lambda *_, **__: None)

    result = add_member(session, teacher, group.id, student.id)

    assert result.student_id == student.id
    session.commit.assert_called_once()


@pytest.mark.parametrize(
    "group_status, student_status, mismatch, expected",
    [
        ("inactive", "active", False, 409),
        ("active", "inactive", False, 422),
        ("active", "active", True, 422),
    ],
)
def test_add_member_rejects_inactive_or_incompatible_entities(
    monkeypatch: pytest.MonkeyPatch,
    group_status: str,
    student_status: str,
    mismatch: bool,
    expected: int,
) -> None:
    teacher = active_profile()
    class_id = uuid4()
    group = group_row(
        owner_id=teacher.profile.id, class_id=class_id, status_value=group_status
    )
    student = student_row(
        class_id=uuid4() if mismatch else class_id, status_value=student_status
    )
    session = Mock(spec=Session)
    monkeypatch.setattr(repository, "get_group", lambda *_, **__: group)
    monkeypatch.setattr(repository, "get_student", lambda *_, **__: student)
    monkeypatch.setattr(repository, "get_class", lambda *_, **__: Mock(status="active"))
    monkeypatch.setattr(repository, "active_membership", lambda *_, **__: None)

    with pytest.raises(Exception) as error:
        add_member(session, teacher, group.id, student.id)

    assert getattr(error.value, "status_code", None) == expected
    session.add.assert_not_called()
    session.commit.assert_not_called()


def test_duplicate_membership_is_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    teacher = active_profile()
    group = group_row(owner_id=teacher.profile.id)
    student = student_row()
    session = Mock(spec=Session)
    monkeypatch.setattr(repository, "get_group", lambda *_, **__: group)
    monkeypatch.setattr(repository, "get_student", lambda *_, **__: student)
    monkeypatch.setattr(
        repository, "active_membership", lambda *_, **__: membership_row(group, student)
    )

    with pytest.raises(Exception) as error:
        add_member(session, teacher, group.id, student.id)

    assert getattr(error.value, "status_code", None) == 409
    session.commit.assert_not_called()


def test_remove_member_deactivates_instead_of_deleting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = active_profile()
    group = group_row(owner_id=teacher.profile.id)
    student = student_row()
    membership = membership_row(group, student)
    session = Mock(spec=Session)
    session.refresh.side_effect = lambda item: setattr(
        item, "deactivated_at", datetime.now(UTC)
    )
    monkeypatch.setattr(repository, "get_group", lambda *_, **__: group)
    monkeypatch.setattr(repository, "get_student", lambda *_, **__: student)
    monkeypatch.setattr(repository, "active_membership", lambda *_, **__: membership)

    result = remove_member(session, teacher, group.id, student.id)

    assert membership.status == "inactive"
    assert membership.deactivated_at is not None
    assert result.status == "inactive"
    session.delete.assert_not_called()
    session.commit.assert_called_once()


def test_members_list_contains_only_allowlisted_student_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = active_profile()
    group = group_row(owner_id=teacher.profile.id)
    student = student_row()
    membership = membership_row(group, student)
    session = Mock(spec=Session)
    monkeypatch.setattr(repository, "get_group", lambda *_, **__: group)
    monkeypatch.setattr(
        repository, "list_members", lambda *_, **__: [(membership, student)]
    )

    result = list_members(session, teacher, group.id)

    assert result[0].display_name == student.display_name
    assert not hasattr(result[0], "user_profile_id")


def test_database_errors_are_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    session = Mock(spec=Session)

    def fail(*_, **__):
        raise OperationalError("SELECT", {}, RuntimeError("private DB detail"))

    monkeypatch.setattr(repository, "list_groups", fail)
    with pytest.raises(Exception) as error:
        list_groups(session, active_profile())
    assert getattr(error.value, "status_code", None) == 503
    assert "private DB detail" not in str(error.value)


def test_membership_constraint_conflict_is_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = active_profile()
    group = group_row(owner_id=teacher.profile.id)
    student = student_row()
    session = Mock(spec=Session)
    session.add.side_effect = lambda item: setattr(item, "id", uuid4())
    session.commit.side_effect = IntegrityError(
        "INSERT", {}, RuntimeError("secret detail")
    )
    monkeypatch.setattr(repository, "get_group", lambda *_, **__: group)
    monkeypatch.setattr(repository, "get_student", lambda *_, **__: student)
    monkeypatch.setattr(repository, "active_membership", lambda *_, **__: None)

    with pytest.raises(Exception) as error:
        add_member(session, teacher, group.id, student.id)

    assert getattr(error.value, "status_code", None) == 409
    assert "secret detail" not in str(error.value)
    session.rollback.assert_called_once()


def test_payloads_reject_client_owned_membership_fields() -> None:
    client, _ = make_client(active_profile())

    group = client.post(
        "/api/v1/groups", json={"name": "Group", "owner_user_profile_id": str(uuid4())}
    )
    member = client.post(
        f"/api/v1/groups/{uuid4()}/members",
        json={
            "student_id": str(uuid4()),
            "status": "active",
            "joined_at": "2020-01-01",
        },
    )

    assert group.status_code == member.status_code == 422


def test_group_repository_locks_lifecycle_rows() -> None:
    session = Mock(spec=Session)
    repository.get_group(session, uuid4(), for_update=True)
    group_sql = str(
        session.scalar.call_args.args[0].compile(dialect=postgresql.dialect())
    )
    assert "FOR UPDATE" in group_sql

    repository.get_class(session, uuid4(), for_update=True)
    class_sql = str(
        session.scalar.call_args.args[0].compile(dialect=postgresql.dialect())
    )
    assert "FOR UPDATE" in class_sql

    repository.get_student(session, uuid4(), for_update=True)
    student_sql = str(
        session.scalar.call_args.args[0].compile(dialect=postgresql.dialect())
    )
    assert "FOR UPDATE" in student_sql
