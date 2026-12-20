"""Database-free question API, validation, authorization, and isolation tests."""

from datetime import UTC, datetime
from unittest.mock import ANY, Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.modules.auth.dependencies import AuthenticatedUser, get_current_user
from app.modules.questions import repository, services
from app.modules.questions.models import Question, QuestionOption
from app.modules.questions.routes import router as questions_router
from app.modules.questions.schemas import (
    QuestionCreate,
    QuestionOptionInput,
    QuestionStatusUpdate,
    QuestionUpdate,
    StaffQuestionResponse,
    StudentSafeOptionResponse,
    StudentSafeQuestionResponse,
)
from app.modules.users import services as user_services
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
)


def profile(*roles: ApplicationRole, user_id=None) -> ActiveUserProfile:
    return ActiveUserProfile(
        profile=UserProfile(
            id=user_id or uuid4(), display_name="Teacher", account_status="active"
        ),
        roles=frozenset(roles),
    )


def question_row(*, owner=None, status_value="draft") -> Question:
    now = datetime.now(UTC)
    return Question(
        id=uuid4(),
        topic_id=uuid4(),
        academic_class_id=uuid4(),
        question_text="Which number is even?",
        difficulty="easy",
        explanation="An even number is divisible by two.",
        status=status_value,
        created_by_user_profile_id=owner,
        created_at=now,
        updated_at=now,
    )


def option_row(question_id, order=1, correct=False) -> QuestionOption:
    return QuestionOption(
        id=uuid4(),
        question_id=question_id,
        option_text=f"Option {order}",
        display_order=order,
        is_correct=correct,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def staff_response(question: Question | None = None) -> StaffQuestionResponse:
    question = question or question_row(owner=uuid4())
    return StaffQuestionResponse(
        id=question.id,
        topic_id=question.topic_id,
        academic_class_id=question.academic_class_id,
        question_text=question.question_text,
        difficulty=question.difficulty,
        explanation=question.explanation,
        status=question.status,
        created_by_user_profile_id=question.created_by_user_profile_id,
        created_at=question.created_at,
        updated_at=question.updated_at,
        options=[
            {
                "id": uuid4(),
                "option_text": "2",
                "display_order": 1,
                "is_correct": True,
            }
        ],
    )


def client_for(current: ActiveUserProfile | None) -> tuple[TestClient, Mock]:
    database = Mock()
    app = FastAPI()
    app.include_router(questions_router, prefix="/api/v1")
    app.dependency_overrides[get_user_session] = lambda: database
    if current is not None:
        app.dependency_overrides[get_active_profile] = lambda: current
    return TestClient(app), database


def test_all_question_routes_are_registered() -> None:
    client, _ = client_for(profile(ApplicationRole.TEACHER))
    paths = client.get("/openapi.json").json()["paths"]
    expected = {
        "/api/v1/questions": {"get", "post"},
        "/api/v1/questions/{question_id}": {"get", "patch"},
        "/api/v1/questions/{question_id}/status": {"patch"},
    }
    assert {path: set(paths[path]) for path in expected} == expected


def test_staff_roles_can_read_answer_keys_and_nonstaff_cannot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = staff_response()
    list_questions = Mock(return_value=[response])
    monkeypatch.setattr(services, "list_questions", list_questions)
    for role in (ApplicationRole.ADMIN, ApplicationRole.TEACHER):
        client, _ = client_for(profile(role))
        result = client.get("/api/v1/questions")
        assert result.status_code == 200
        assert result.json()[0]["options"][0]["is_correct"] is True
        assert "explanation" in result.json()[0]

    denied, database = client_for(profile())
    assert denied.get("/api/v1/questions").status_code == 403
    database.commit.assert_not_called()
    assert list_questions.call_count == 2

    unauthenticated = FastAPI()
    unauthenticated.include_router(questions_router, prefix="/api/v1")
    unauthenticated.dependency_overrides[get_user_session] = lambda: Mock()
    response = TestClient(unauthenticated).get("/api/v1/questions")
    assert response.status_code == 401


@pytest.mark.parametrize("missing", [True, False])
def test_missing_or_inactive_profiles_are_denied_before_question_lookup(
    monkeypatch: pytest.MonkeyPatch,
    missing: bool,
) -> None:
    app = FastAPI()
    app.include_router(questions_router, prefix="/api/v1")
    app.dependency_overrides[get_user_session] = lambda: Mock()
    identity = uuid4()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        user_id=str(identity)
    )
    monkeypatch.setattr(user_services, "get_user_profile", lambda *_: None)
    if not missing:
        inactive = UserProfile(
            id=identity, display_name="Suspended", account_status="suspended"
        )
        monkeypatch.setattr(user_services, "get_user_profile", lambda *_: inactive)
    list_questions = Mock(return_value=[])
    monkeypatch.setattr(services, "list_questions", list_questions)

    assert TestClient(app).get("/api/v1/questions").status_code == 403
    list_questions.assert_not_called()


def test_question_list_filters_are_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = client_for(profile(ApplicationRole.TEACHER))
    list_questions = Mock(return_value=[])
    monkeypatch.setattr(services, "list_questions", list_questions)
    values = {key: uuid4() for key in ("topic_id", "academic_class_id")}
    result = client.get(
        "/api/v1/questions",
        params={
            **{key: str(value) for key, value in values.items()},
            "difficulty": "hard",
            "status": "published",
        },
    )
    assert result.status_code == 200
    list_questions.assert_called_once_with(
        ANY,
        topic_id=values["topic_id"],
        academic_class_id=values["academic_class_id"],
        difficulty="hard",
        status_value="published",
    )


def test_request_normalization_and_strict_payload_validation() -> None:
    data = QuestionCreate.model_validate(
        {
            "topic_id": str(uuid4()),
            "academic_class_id": str(uuid4()),
            "question_text": "  Prompt?  ",
            "difficulty": "easy",
            "explanation": "  private note  ",
            "options": [{"option_text": "  A  ", "display_order": 32767}],
        }
    )
    assert data.question_text == "Prompt?"
    assert data.explanation == "private note"
    assert data.options[0].option_text == "A"
    # Drafts may start with no options or one incomplete option.
    assert (
        QuestionCreate(
            topic_id=uuid4(),
            academic_class_id=uuid4(),
            question_text="Draft",
            difficulty="medium",
        ).options
        == []
    )

    invalid = (
        {"question_text": "  "},
        {"options": [{"option_text": " ", "display_order": 1}]},
        {"options": [{"option_text": "A", "display_order": 0}]},
        {"options": [{"option_text": "A", "display_order": 32768}]},
        {
            "options": [
                {"option_text": "A", "display_order": 1},
                {"option_text": "B", "display_order": 1},
            ]
        },
        {
            "options": [
                {"option_text": "A", "display_order": 1, "is_correct": True},
                {"option_text": "B", "display_order": 2, "is_correct": True},
            ]
        },
        {"status": "published"},
        {"created_by_user_profile_id": str(uuid4())},
        {"role": "admin"},
    )
    base = {
        "topic_id": str(uuid4()),
        "academic_class_id": str(uuid4()),
        "question_text": "Prompt",
        "difficulty": "easy",
    }
    for update in invalid:
        with pytest.raises(ValueError):
            QuestionCreate.model_validate({**base, **update})
    for update in ({}, {"status": "published"}, {"id": str(uuid4())}):
        with pytest.raises(ValueError):
            QuestionUpdate.model_validate(update)
    with pytest.raises(ValueError):
        QuestionStatusUpdate.model_validate({"status": "ready"})


def test_student_safe_schema_and_serialization_exclude_answer_key() -> None:
    safe = StudentSafeQuestionResponse(
        id=uuid4(),
        question_text="Pick the even number.",
        options=[
            StudentSafeOptionResponse(id=uuid4(), option_text="2", display_order=1)
        ],
    )
    payload = safe.model_dump(mode="json")
    assert set(payload) == {"id", "question_text", "options"}
    assert set(payload["options"][0]) == {"id", "option_text", "display_order"}
    schema = StudentSafeQuestionResponse.model_json_schema()
    assert set(schema["properties"]) == {"id", "question_text", "options"}
    safe_option_schema = schema["$defs"]["StudentSafeOptionResponse"]
    assert set(safe_option_schema["properties"]) == {
        "id",
        "option_text",
        "display_order",
    }


def test_create_uses_verified_profile_as_author_and_commits_atomically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = profile(ApplicationRole.TEACHER)
    session = Mock()
    created = []

    def add(item):
        if isinstance(item, Question):
            item.id = uuid4()
            item.created_at = datetime.now(UTC)
            item.updated_at = item.created_at
        created.append(item)

    session.add.side_effect = add
    session.refresh.side_effect = lambda item: None
    monkeypatch.setattr(repository, "lock_catalog_eligibility", Mock())
    monkeypatch.setattr(repository, "get_options", lambda *_: [])
    data = QuestionCreate(
        topic_id=uuid4(),
        academic_class_id=uuid4(),
        question_text="  Prompt  ",
        difficulty="easy",
        options=[QuestionOptionInput(option_text="  A ", display_order=1)],
    )
    response = services.create_question(session, current, data)
    question = next(item for item in created if isinstance(item, Question))
    assert question.created_by_user_profile_id == current.profile.id
    assert response.question_text == "Prompt"
    assert response.options == []
    session.commit.assert_called_once()
    session.rollback.assert_not_called()


def test_teacher_cannot_edit_another_authors_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = profile(ApplicationRole.TEACHER)
    question = question_row(owner=uuid4())
    session = Mock()
    monkeypatch.setattr(repository, "get_question", lambda *_args, **_kwargs: question)
    with pytest.raises(Exception) as error:
        services.update_question(
            session,
            current,
            question.id,
            QuestionUpdate(question_text="Changed"),
        )
    assert getattr(error.value, "status_code", None) == 403
    session.commit.assert_not_called()
    session.rollback.assert_called_once()


def test_admin_can_edit_any_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    current = profile(ApplicationRole.ADMIN)
    question = question_row(owner=uuid4())
    session = Mock()
    monkeypatch.setattr(repository, "get_question", lambda *_args, **_kwargs: question)
    monkeypatch.setattr(repository, "get_options", lambda *_: [])
    session.refresh.side_effect = lambda item: None
    response = services.update_question(
        session,
        current,
        question.id,
        QuestionUpdate(question_text="Admin edit"),
    )
    assert response.question_text == "Admin edit"
    session.commit.assert_called_once()


def test_update_rejects_concurrent_question_classification_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = profile(ApplicationRole.ADMIN)
    question = question_row(owner=current.profile.id)
    initial_topic_id = question.topic_id
    initial_class_id = question.academic_class_id
    new_topic_id = uuid4()
    new_class_id = uuid4()
    session = Mock()
    calls = 0

    def get_question(*_args, for_update=False):
        nonlocal calls
        calls += 1
        if for_update:
            question.topic_id = uuid4()
            question.academic_class_id = uuid4()
        return question

    monkeypatch.setattr(repository, "get_question", get_question)
    lock_eligibility = Mock()
    monkeypatch.setattr(repository, "lock_catalog_eligibility", lock_eligibility)

    with pytest.raises(Exception) as error:
        services.update_question(
            session,
            current,
            question.id,
            QuestionUpdate(topic_id=new_topic_id, academic_class_id=new_class_id),
        )

    assert getattr(error.value, "status_code", None) == 409
    lock_eligibility.assert_called_once_with(session, new_topic_id, new_class_id)
    assert calls == 2
    assert (question.topic_id, question.academic_class_id) != (
        initial_topic_id,
        initial_class_id,
    )
    session.commit.assert_not_called()
    session.rollback.assert_called_once()


def test_publication_rejects_concurrent_question_classification_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = profile(ApplicationRole.TEACHER)
    question = question_row(owner=current.profile.id, status_value="in_review")
    initial_topic_id = question.topic_id
    initial_class_id = question.academic_class_id
    session = Mock()
    calls = 0

    def get_question(*_args, for_update=False):
        nonlocal calls
        calls += 1
        if for_update:
            question.topic_id = uuid4()
            question.academic_class_id = uuid4()
        return question

    monkeypatch.setattr(repository, "get_question", get_question)
    lock_eligibility = Mock()
    monkeypatch.setattr(repository, "lock_catalog_eligibility", lock_eligibility)

    with pytest.raises(Exception) as error:
        services.update_question_status(
            session,
            current,
            question.id,
            QuestionStatusUpdate(status="published"),
        )

    assert getattr(error.value, "status_code", None) == 409
    lock_eligibility.assert_called_once_with(
        session, initial_topic_id, initial_class_id
    )
    assert calls == 2
    assert question.status == "in_review"
    session.commit.assert_not_called()
    session.rollback.assert_called_once()


def test_teacher_can_review_another_authors_valid_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = profile(ApplicationRole.TEACHER)
    question = question_row(owner=uuid4(), status_value="in_review")
    options = [option_row(question.id, 1, True), option_row(question.id, 2)]
    session = Mock()
    monkeypatch.setattr(repository, "get_question", lambda *_args, **_kwargs: question)
    monkeypatch.setattr(repository, "lock_catalog_eligibility", Mock())
    monkeypatch.setattr(repository, "get_options", lambda *_: options)
    session.refresh.side_effect = lambda item: None
    response = services.update_question_status(
        session, current, question.id, QuestionStatusUpdate(status="published")
    )
    assert response.status == "published"
    session.commit.assert_called_once()


def test_teacher_cannot_archive_another_authors_published_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = profile(ApplicationRole.TEACHER)
    question = question_row(owner=uuid4(), status_value="published")
    session = Mock()
    monkeypatch.setattr(repository, "get_question", lambda *_args, **_kwargs: question)
    with pytest.raises(Exception) as error:
        services.update_question_status(
            session, current, question.id, QuestionStatusUpdate(status="archived")
        )
    assert getattr(error.value, "status_code", None) == 403
    session.commit.assert_not_called()


def test_invalid_transition_is_rejected_and_return_to_draft_needs_no_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = profile(ApplicationRole.TEACHER)
    question = question_row(owner=current.profile.id, status_value="draft")
    session = Mock()
    monkeypatch.setattr(repository, "get_question", lambda *_args, **_kwargs: question)
    lock_catalog = Mock()
    monkeypatch.setattr(repository, "lock_catalog_eligibility", lock_catalog)
    with pytest.raises(Exception) as error:
        services.update_question_status(
            session, current, question.id, QuestionStatusUpdate(status="published")
        )
    assert getattr(error.value, "status_code", None) == 409
    lock_catalog.assert_called_once()
    session.rollback.assert_called_once()

    question.status = "in_review"
    session.reset_mock()
    monkeypatch.setattr(repository, "get_options", lambda *_: [])
    session.refresh.side_effect = lambda item: None
    response = services.update_question_status(
        session, current, question.id, QuestionStatusUpdate(status="draft")
    )
    assert response.status == "draft"
    lock_catalog.assert_called_once()
    session.commit.assert_called_once()


def test_in_review_option_replacement_rejects_incomplete_answer_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = profile(ApplicationRole.TEACHER)
    question = question_row(owner=current.profile.id, status_value="in_review")
    session = Mock()
    monkeypatch.setattr(repository, "get_question", lambda *_args, **_kwargs: question)
    with pytest.raises(Exception) as error:
        services.update_question(
            session,
            current,
            question.id,
            QuestionUpdate(
                options=[QuestionOptionInput(option_text="Only", display_order=1)]
            ),
        )
    assert getattr(error.value, "status_code", None) == 422
    session.delete.assert_not_called()
    session.commit.assert_not_called()


def test_question_read_failure_is_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    session = Mock()
    monkeypatch.setattr(
        repository,
        "list_questions",
        Mock(side_effect=OperationalError("select", {}, RuntimeError("secret"))),
    )
    with pytest.raises(Exception) as error:
        services.list_questions(session)
    assert getattr(error.value, "status_code", None) == 503
    assert "secret" not in str(error.value)


def test_database_lock_query_refreshes_loaded_question_state() -> None:
    from sqlalchemy.dialects import postgresql

    question_id = uuid4()
    session = Mock()
    repository.get_question(session, question_id, for_update=True)
    statement = session.scalar.call_args.args[0]
    query = str(statement.compile(dialect=postgresql.dialect()))
    assert "WHERE questions.id" in query
    assert "FOR UPDATE" in query
    assert statement.get_execution_options()["populate_existing"] is True
