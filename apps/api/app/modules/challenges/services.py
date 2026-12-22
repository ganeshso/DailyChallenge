"""Authorized challenge management use cases."""

from datetime import UTC, date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, status
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.challenges import repository
from app.modules.challenges.models import Challenge
from app.modules.challenges.schemas import (
    ChallengeCreate,
    ChallengeResponse,
    ChallengeUpdate,
)
from app.modules.challenges.timezones import resolve_closes_at
from app.modules.groups.models import LearningGroup
from app.modules.questions import repository as question_repository
from app.modules.questions.models import Question
from app.modules.users.models import ApplicationRole
from app.modules.users.services import ActiveUserProfile

PUBLICATION_UNAVAILABLE = (
    "Challenge publication is unavailable until participant snapshots and "
    "transactional outbox integration are implemented."
)
CLOSURE_UNAVAILABLE = (
    "Challenge closure is unavailable until transactional outbox integration "
    "is implemented."
)


def list_challenges(
    session: Session,
    current: ActiveUserProfile,
    *,
    learning_group_id: UUID | None,
    status_value: str | None,
    date_from: date | None,
    date_to: date | None,
    limit: int,
    offset: int,
) -> list[ChallengeResponse]:
    """List challenges while applying teacher ownership in the query."""
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(422, "date_from cannot be after date_to.")
    owner_id = None if ApplicationRole.ADMIN in current.roles else current.profile.id
    try:
        rows = repository.list_challenges(
            session,
            owner_id=owner_id,
            learning_group_id=learning_group_id,
            status_value=status_value,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
        return [_response(row) for row in rows]
    except SQLAlchemyError:
        raise _unavailable() from None


def get_challenge(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> ChallengeResponse:
    """Retrieve a challenge only when caller can manage its group."""
    try:
        challenge = repository.get_challenge(session, challenge_id)
        if challenge is None:
            raise _not_found()
        group = repository.get_group(session, challenge.learning_group_id)
        _require_group_access(current, group)
        return _response(challenge)
    except HTTPException:
        raise
    except SQLAlchemyError:
        raise _unavailable() from None


def create_challenge(
    session: Session, current: ActiveUserProfile, data: ChallengeCreate
) -> ChallengeResponse:
    """Create an authorized draft after locking and validating references."""
    try:
        group = _require_active_group(
            session, current, data.learning_group_id, for_update=True
        )
        question = _require_published_question(session, data.question_id)
        _require_compatible_class(group, question)
        closes_at = _future_close_time(data.closes_at, data.time_zone)
        challenge = Challenge(
            learning_group_id=group.id,
            question_id=question.id,
            created_by_user_profile_id=current.profile.id,
            challenge_date=data.challenge_date,
            time_zone=data.time_zone,
            status="draft",
            closes_at=closes_at,
        )
        session.add(challenge)
        session.commit()
        session.refresh(challenge)
        return _response(challenge)
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError as error:
        session.rollback()
        raise _integrity_error(error) from None
    except DBAPIError as error:
        session.rollback()
        raise _database_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None
    except Exception:
        session.rollback()
        raise


def update_challenge(
    session: Session,
    current: ActiveUserProfile,
    challenge_id: UUID,
    data: ChallengeUpdate,
) -> ChallengeResponse:
    """Patch only draft content, locking and revalidating its dependencies."""
    try:
        challenge = repository.get_challenge(session, challenge_id, for_update=True)
        if challenge is None:
            raise _not_found()
        current_group = repository.get_group(session, challenge.learning_group_id)
        _require_group_access(current, current_group)
        if challenge.status != "draft":
            raise HTTPException(409, "Only draft challenges can be edited.")

        changes = data.model_dump(exclude_unset=True)
        group_id = changes.get("learning_group_id", challenge.learning_group_id)
        question_id = changes.get("question_id", challenge.question_id)
        time_zone = changes.get("time_zone", challenge.time_zone)
        group = _require_active_group(session, current, group_id, for_update=True)
        question = _require_published_question(session, question_id)
        _require_compatible_class(group, question)
        _validate_time_zone(time_zone)
        closes_at = changes.get("closes_at")
        if closes_at is not None:
            changes["closes_at"] = _future_close_time(closes_at, time_zone)
        else:
            _require_future(challenge.closes_at)
        for field_name, value in changes.items():
            setattr(challenge, field_name, value)
        session.commit()
        session.refresh(challenge)
        return _response(challenge)
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError as error:
        session.rollback()
        raise _integrity_error(error) from None
    except DBAPIError as error:
        session.rollback()
        raise _database_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None
    except Exception:
        session.rollback()
        raise


def publish_challenge(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> ChallengeResponse:
    """Validate readiness and fail closed until atomic dependencies exist."""
    try:
        challenge = repository.get_challenge(session, challenge_id, for_update=True)
        if challenge is None:
            raise _not_found()
        group = _require_active_group(
            session, current, challenge.learning_group_id, for_update=True
        )
        if challenge.status == "published":
            return _response(challenge)
        if challenge.status != "draft":
            raise HTTPException(409, "Only draft challenges can be published.")
        question = _require_published_question(session, challenge.question_id)
        _require_compatible_class(group, question)
        _require_future(challenge.closes_at)
        eligible_count = repository.eligible_student_count(
            session, group_id=group.id, academic_class_id=question.academic_class_id
        )
        if eligible_count == 0:
            raise HTTPException(
                422, "At least one eligible active student is required to publish."
            )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, PUBLICATION_UNAVAILABLE
        )
    except HTTPException:
        session.rollback()
        raise
    except DBAPIError as error:
        session.rollback()
        raise _database_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def close_challenge(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> ChallengeResponse:
    """Return an existing close idempotently; block incomplete new closures."""
    try:
        challenge = repository.get_challenge(session, challenge_id, for_update=True)
        if challenge is None:
            raise _not_found()
        group = repository.get_group(session, challenge.learning_group_id)
        _require_group_access(current, group)
        if challenge.status == "closed":
            return _response(challenge)
        if challenge.status != "published":
            raise HTTPException(409, "Only published challenges can be closed.")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, CLOSURE_UNAVAILABLE)
    except HTTPException:
        session.rollback()
        raise
    except DBAPIError as error:
        session.rollback()
        raise _database_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def _require_active_group(
    session: Session,
    current: ActiveUserProfile,
    group_id: UUID,
    *,
    for_update: bool,
) -> LearningGroup:
    group = repository.get_group(session, group_id, for_update=for_update)
    _require_group_access(current, group)
    if group.status != "active":
        raise HTTPException(422, "An active learning group is required.")
    return group


def _require_group_access(
    current: ActiveUserProfile, group: LearningGroup | None
) -> None:
    if group is None or (
        ApplicationRole.ADMIN not in current.roles
        and group.owner_user_profile_id != current.profile.id
    ):
        raise _not_found()


def _require_published_question(session: Session, question_id: UUID) -> Question:
    snapshot = question_repository.get_question(session, question_id)
    if snapshot is None:
        raise HTTPException(422, "The selected question does not exist.")
    question_repository.lock_catalog_eligibility(
        session, snapshot.topic_id, snapshot.academic_class_id
    )
    question = question_repository.get_question(session, question_id, for_update=True)
    if question is None:
        raise HTTPException(409, "Question changed during validation. Please retry.")
    if (question.topic_id, question.academic_class_id) != (
        snapshot.topic_id,
        snapshot.academic_class_id,
    ):
        raise HTTPException(409, "Question classification changed. Please retry.")
    if question.status != "published":
        raise HTTPException(422, "A currently published question is required.")
    return question


def _require_compatible_class(group: LearningGroup, question: Question) -> None:
    if (
        group.academic_class_id is not None
        and group.academic_class_id != question.academic_class_id
    ):
        raise HTTPException(422, "The question does not match the group's class.")


def _validate_time_zone(time_zone: str) -> None:
    try:
        ZoneInfo(time_zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise HTTPException(422, "A valid IANA time_zone is required.") from None


def _future_close_time(value: datetime, time_zone: str) -> datetime:
    closes_at = resolve_closes_at(value, time_zone)
    _require_future(closes_at)
    return closes_at


def _require_future(closes_at: datetime) -> None:
    if closes_at <= datetime.now(UTC):
        raise HTTPException(422, "closes_at must be in the future.")


def _response(challenge: Challenge) -> ChallengeResponse:
    return ChallengeResponse.model_validate(challenge)


def _constraint_name(error: IntegrityError) -> str | None:
    return getattr(getattr(error.orig, "diag", None), "constraint_name", None)


def _integrity_error(error: IntegrityError) -> HTTPException:
    constraint = _constraint_name(error)
    if constraint == "uq_challenges_group_date":
        return HTTPException(409, "A challenge already exists for this group and date.")
    if constraint in {
        "fk_challenges_group",
        "fk_challenges_question",
        "fk_challenges_creator",
    }:
        return HTTPException(422, "A selected challenge reference is invalid.")
    return HTTPException(409, "Challenge data conflicts with stored records.")


def _database_error(error: DBAPIError) -> HTTPException:
    if getattr(error.orig, "sqlstate", None) in {
        "P0001",
        "23505",
        "23514",
        "23503",
    }:
        return HTTPException(
            409, "Challenge lifecycle or data conflicts with stored records."
        )
    return _unavailable()


def _not_found() -> HTTPException:
    return HTTPException(404, "Challenge not found.")


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Database is unavailable.",
    )
