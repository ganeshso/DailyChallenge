"""Authorized challenge management use cases."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, status
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.modules.challenges import repository
from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.challenges.schemas import (
    DEFAULT_LIFECYCLE_SETTINGS,
    ChallengeCreate,
    ChallengeResponse,
    ChallengeUpdate,
)
from app.modules.challenges.timezones import resolve_closes_at
from app.modules.classes.models import AcademicClass
from app.modules.groups.models import LearningGroup
from app.modules.messaging import repository as outbox_repository
from app.modules.messaging.contracts import PollOption, PublishPollRequest
from app.modules.questions import repository as question_repository
from app.modules.questions.models import Question
from app.modules.students.models import Student
from app.modules.users.models import ApplicationRole
from app.modules.users.services import ActiveUserProfile


@dataclass(frozen=True, slots=True)
class _LockedPublicationContext:
    """Earlier resources locked in order before the challenge row is acquired."""

    session_identity: int
    transaction_identity: int
    challenge_group_id: UUID
    challenge_question_id: UUID
    group: LearningGroup
    question: Question
    eligible_students: tuple[Student, ...]
    academic_class: AcademicClass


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
        closes_at = (
            _future_close_time(data.closes_at, data.time_zone)
            if data.closes_at is not None
            else datetime.now(UTC) + timedelta(minutes=data.poll_duration_minutes)
        )
        challenge = Challenge(
            learning_group_id=group.id,
            question_id=question.id,
            created_by_user_profile_id=current.profile.id,
            challenge_date=data.challenge_date,
            time_zone=data.time_zone,
            status="draft",
            closes_at=closes_at,
            lifecycle_policy_version="participation-v1",
            **_configuration_values(data.model_dump()),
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
        snapshot = repository.get_challenge(session, challenge_id)
        if snapshot is None:
            raise _not_found()
        source_fields = (
            snapshot.learning_group_id,
            snapshot.question_id,
            snapshot.challenge_date,
            snapshot.time_zone,
            snapshot.closes_at,
            snapshot.lifecycle_policy_version,
            *_configuration_values(
                {name: getattr(snapshot, name) for name in DEFAULT_LIFECYCLE_SETTINGS}
            ).values(),
        )
        changes = data.model_dump(exclude_unset=True)
        group_id = changes.get("learning_group_id", snapshot.learning_group_id)
        question_id = changes.get("question_id", snapshot.question_id)
        time_zone = changes.get("time_zone", snapshot.time_zone)
        date_value = changes.get("challenge_date", snapshot.challenge_date)
        groups = repository.lock_groups(session, {snapshot.learning_group_id, group_id})
        current_group = groups.get(snapshot.learning_group_id)
        _require_group_access(current, current_group)
        group = groups.get(group_id)
        _require_group_access(current, group)
        if group.status != "active":
            raise HTTPException(422, "An active learning group is required.")
        question = _require_published_question(session, question_id)
        _require_compatible_class(group, question)
        _validate_time_zone(time_zone)
        closes_at = changes.get("closes_at")
        if closes_at is not None:
            closes_at = _future_close_time(closes_at, time_zone)
        else:
            closes_at = snapshot.closes_at
        if snapshot.lifecycle_policy_version == "legacy-current-v1":
            _require_future(closes_at)
            _validate_challenge_day(date_value, closes_at, time_zone)

        challenge = repository.get_challenge(session, challenge_id, for_update=True)
        if challenge is None:
            raise _not_found()
        locked_fields = (
            challenge.learning_group_id,
            challenge.question_id,
            challenge.challenge_date,
            challenge.time_zone,
            challenge.closes_at,
            challenge.lifecycle_policy_version,
            *_configuration_values(
                {name: getattr(challenge, name) for name in DEFAULT_LIFECYCLE_SETTINGS}
            ).values(),
        )
        if locked_fields != source_fields:
            raise HTTPException(
                409, "Challenge changed during validation. Please retry."
            )
        if challenge.status != "draft":
            raise HTTPException(409, "Only draft challenges can be edited.")
        setting_names = set(DEFAULT_LIFECYCLE_SETTINGS)
        if setting_names.intersection(changes):
            values = _configuration_values(
                {
                    name: changes.get(
                        name,
                        getattr(challenge, name)
                        if challenge.lifecycle_policy_version == "participation-v1"
                        else DEFAULT_LIFECYCLE_SETTINGS[name],
                    )
                    for name in setting_names
                }
            )
            challenge.lifecycle_policy_version = "participation-v1"
            for name, value in values.items():
                setattr(challenge, name, value)
        if "closes_at" in changes:
            changes["closes_at"] = closes_at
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
    """Atomically snapshot eligible students, publish, and enqueue poll work."""
    try:
        snapshot = repository.get_challenge(session, challenge_id)
        if snapshot is None:
            raise _not_found()
        source_group_id = snapshot.learning_group_id
        source_question_id = snapshot.question_id
        source_status = snapshot.status
        if source_status == "published":
            group = repository.get_group(session, source_group_id, for_update=True)
            _require_group_access(current, group)
            challenge = repository.get_challenge(session, challenge_id, for_update=True)
            if challenge is None:
                raise _not_found()
            if challenge.learning_group_id != source_group_id:
                raise HTTPException(
                    409, "Challenge changed during validation. Please retry."
                )
            if challenge.status == "published":
                result = _response(challenge)
                session.commit()
                return result
            raise HTTPException(
                409, "Challenge changed during validation. Please retry."
            )
        context = _lock_publication_context(
            session,
            current,
            group_id=source_group_id,
            question_id=source_question_id,
        )
        if (
            context.challenge_group_id != source_group_id
            or context.challenge_question_id != source_question_id
            or context.group.id != source_group_id
            or context.question.id != source_question_id
        ):
            raise HTTPException(409, "Publication context changed. Please retry.")
        challenge = repository.get_challenge(session, challenge_id, for_update=True)
        if challenge is None:
            raise _not_found()
        if (challenge.learning_group_id, challenge.question_id) != (
            source_group_id,
            source_question_id,
        ):
            raise HTTPException(
                409, "Challenge changed during validation. Please retry."
            )
        if challenge.status == "published":
            result = _response(challenge)
            session.commit()
            return result
        if challenge.status != "draft":
            raise HTTPException(409, "Only draft challenges can be published.")
        _require_compatible_class(context.group, context.question)
        if challenge.lifecycle_policy_version == "legacy-current-v1":
            _require_future(challenge.closes_at)
            _validate_challenge_day(
                challenge.challenge_date, challenge.closes_at, challenge.time_zone
            )
        if (
            datetime.now(ZoneInfo(challenge.time_zone)).date()
            != challenge.challenge_date
        ):
            raise HTTPException(
                422, "A challenge can only be published on its local challenge_date."
            )
        if not context.eligible_students:
            raise HTTPException(
                422, "At least one eligible active student is required to publish."
            )
        options = question_repository.get_options(session, source_question_id)
        published_at = datetime.now(UTC).replace(microsecond=0)
        poll_question_text = context.question.question_text
        if challenge.lifecycle_policy_version == "participation-v1":
            settings = _configuration_values(
                {name: getattr(challenge, name) for name in DEFAULT_LIFECYCLE_SETTINGS}
            )
            closes_at = _publication_deadline(
                published_at, settings["poll_duration_minutes"]
            )
            participant_count = len(context.eligible_students)
            participation_count = _required_count(
                participant_count, settings["participation_threshold_percent"]
            )
            early_completion_count = _required_count(
                participant_count, settings["early_completion_threshold_percent"]
            )
            poll_question_text = _poll_question_with_instructions(
                context.question.question_text, settings["answer_revision_minutes"]
            )
            if not 2 <= len(options) <= 12 or any(
                not option.option_text.strip() or len(option.option_text) > 100
                for option in options
            ):
                raise HTTPException(
                    422,
                    "Published poll options must fit the provider's 2–12 option, "
                    "100-character limits.",
                )
            challenge.closes_at = closes_at
        create_participant_snapshot(
            session,
            challenge=challenge,
            publication_context=context,
            snapshot_at=published_at,
        )
        if challenge.lifecycle_policy_version == "participation-v1":
            challenge.eligible_participant_count = participant_count
            challenge.participation_required_count = participation_count
            challenge.early_completion_required_count = early_completion_count
        challenge.status = "published"
        challenge.published_at = published_at
        poll_request = PublishPollRequest(
            challenge_id=challenge.id,
            learning_group_id=source_group_id,
            question_id=source_question_id,
            question_text=poll_question_text,
            closes_at=(
                challenge.closes_at
                if challenge.lifecycle_policy_version == "participation-v1"
                else None
            ),
            options=tuple(
                PollOption(
                    option_id=option.id,
                    text=option.option_text,
                    display_order=option.display_order,
                )
                for option in options
            ),
            idempotency_key=f"challenge-published:{challenge.id}",
        )
        outbox_repository.add_event(
            session,
            challenge_id=challenge.id,
            event_type="challenge_published",
            idempotency_key=poll_request.idempotency_key,
            payload=poll_request.model_dump(mode="json"),
        )
        session.commit()
        session.refresh(challenge)
        return _response(challenge)
    except HTTPException:
        session.rollback()
        raise
    except DBAPIError as error:
        session.rollback()
        raise _database_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None
    except Exception:
        session.rollback()
        raise


def close_challenge(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> ChallengeResponse:
    """Atomically close a published challenge and enqueue its close event."""
    try:
        snapshot = repository.get_challenge(session, challenge_id)
        if snapshot is None:
            raise _not_found()
        source_group_id = snapshot.learning_group_id
        group = repository.get_group(session, source_group_id, for_update=True)
        _require_group_access(current, group)
        challenge = repository.get_challenge(session, challenge_id, for_update=True)
        if challenge is None:
            raise _not_found()
        if challenge.learning_group_id != source_group_id:
            raise HTTPException(
                409, "Challenge changed during validation. Please retry."
            )
        if challenge.status == "closed":
            return _response(challenge)
        if challenge.status != "published":
            raise HTTPException(409, "Only published challenges can be closed.")
        closed_at = datetime.now(UTC)
        challenge.status = "closed"
        challenge.closed_at = closed_at
        outbox_repository.suppress_pending_participation_encouragement(
            session, challenge.id
        )
        outbox_repository.add_event(
            session,
            challenge_id=challenge.id,
            event_type="challenge_closed",
            idempotency_key=f"challenge-closed:{challenge.id}",
            payload={
                "challenge_id": str(challenge.id),
                "learning_group_id": str(source_group_id),
            },
        )
        session.commit()
        session.refresh(challenge)
        return _response(challenge)
    except HTTPException:
        session.rollback()
        raise
    except DBAPIError as error:
        session.rollback()
        raise _database_error(error) from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None
    except Exception:
        session.rollback()
        raise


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


def _lock_publication_context(
    session: Session,
    current: ActiveUserProfile,
    *,
    group_id: UUID,
    question_id: UUID,
) -> _LockedPublicationContext:
    """Lock roster, group, catalog, and question in the shared global order."""
    group_snapshot = repository.get_group(session, group_id)
    _require_group_access(current, group_snapshot)
    question_snapshot = question_repository.get_question(session, question_id)
    if question_snapshot is None:
        raise HTTPException(422, "The selected question does not exist.")
    initial_student_ids = repository.eligible_student_ids(
        session,
        group_id=group_id,
        academic_class_id=question_snapshot.academic_class_id,
    )
    locked_students = repository.lock_students_by_ids(session, initial_student_ids)
    if [student.id for student in locked_students] != initial_student_ids:
        raise HTTPException(
            409, "Eligible roster changed during publication. Please retry."
        )
    group = _require_active_group(session, current, group_id, for_update=True)
    question = _require_published_question(session, question_id)
    if question.academic_class_id != question_snapshot.academic_class_id:
        raise HTTPException(409, "Question classification changed. Please retry.")
    _require_compatible_class(group, question)
    academic_class = repository.get_academic_class(
        session, question.academic_class_id, for_update=True
    )
    if academic_class is None or academic_class.status != "active":
        raise HTTPException(422, "An active question class is required.")
    final_student_ids = repository.eligible_student_ids(
        session, group_id=group_id, academic_class_id=question.academic_class_id
    )
    if final_student_ids != initial_student_ids:
        raise HTTPException(
            409, "Eligible roster changed during publication. Please retry."
        )
    return _LockedPublicationContext(
        session_identity=id(session),
        transaction_identity=id(session.get_transaction()),
        challenge_group_id=group_id,
        challenge_question_id=question_id,
        group=group,
        question=question,
        eligible_students=tuple(locked_students),
        academic_class=academic_class,
    )


def create_participant_snapshot(
    session: Session,
    *,
    challenge: Challenge,
    publication_context: _LockedPublicationContext,
    snapshot_at: datetime | None = None,
) -> list[ChallengeParticipant]:
    """Stage a complete draft snapshot in the caller's publication transaction.

    The context must be created by ``_lock_publication_context`` in this same
    session, which holds student, group, catalog, and question locks in order.
    This helper then locks and refreshes the challenge last,
    before inserting participants. The INSERT trigger reacquires that same
    challenge lock in this transaction. The caller publishes the challenge
    before commit; database constraints enforce a nonempty published snapshot,
    while this service verifies that the participant IDs equal the full roster.
    """
    active_transaction = session.get_transaction()
    if (
        active_transaction is None
        or publication_context.session_identity != id(session)
        or publication_context.transaction_identity != id(active_transaction)
    ):
        raise HTTPException(409, "Publication locks must use the caller's transaction.")
    eligible_students = publication_context.eligible_students
    academic_class = publication_context.academic_class
    locked_challenge = repository.get_challenge(session, challenge.id, for_update=True)
    if locked_challenge is None:
        raise _not_found()
    if (
        locked_challenge.learning_group_id,
        locked_challenge.question_id,
    ) != (
        publication_context.challenge_group_id,
        publication_context.challenge_question_id,
    ):
        raise HTTPException(
            409, "Challenge changed during snapshot preparation. Retry."
        )
    challenge = locked_challenge
    if repository.participants_for_challenge(session, challenge.id):
        raise HTTPException(
            409, "A participant snapshot already exists for this challenge."
        )
    if challenge.status != "draft" or challenge.published_at is not None:
        raise HTTPException(409, "Participant snapshots can only be staged for drafts.")
    if not eligible_students:
        raise HTTPException(422, "At least one eligible active student is required.")
    question = question_repository.get_question(session, challenge.question_id)
    if question is None or question.academic_class_id != academic_class.id:
        raise HTTPException(
            409, "Challenge snapshot classification changed. Please retry."
        )
    supplied_ids = [student.id for student in eligible_students]
    if supplied_ids != sorted(set(supplied_ids)):
        raise HTTPException(409, "Eligible students must be unique and ordered by ID.")
    current_ids = repository.eligible_student_ids(
        session,
        group_id=challenge.learning_group_id,
        academic_class_id=academic_class.id,
    )
    if supplied_ids != current_ids:
        raise HTTPException(
            409, "Eligible roster changed during publication. Please retry."
        )
    snapshot_time = snapshot_at or datetime.now(UTC)
    participants = [
        ChallengeParticipant(
            challenge_id=challenge.id,
            student_id=student.id,
            display_name_snapshot=student.display_name,
            grade_level_snapshot=academic_class.grade_level,
            snapshot_at=snapshot_time,
        )
        for student in eligible_students
    ]
    session.add_all(participants)
    session.flush()
    return participants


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


def _configuration_values(values: dict[str, object]) -> dict[str, int]:
    """Return all six validated settings, filling only legacy draft defaults."""
    return {
        name: int(default if values.get(name) is None else values[name])
        for name, default in DEFAULT_LIFECYCLE_SETTINGS.items()
    }


def _required_count(participant_count: int, threshold_percent: int) -> int:
    """Compute exact integer ceiling for a percent of a nonempty snapshot."""
    if participant_count < 1 or not 1 <= threshold_percent <= 100:
        raise HTTPException(422, "A nonempty participant snapshot is required.")
    return (participant_count * threshold_percent + 99) // 100


def _publication_deadline(
    published_at: datetime, poll_duration_minutes: int
) -> datetime:
    """Anchor the sole new-policy deadline to actual publication time."""
    return published_at + timedelta(minutes=poll_duration_minutes)


def _poll_question_with_instructions(question_text: str, revision_minutes: int) -> str:
    instructions = (
        f" [Revise for {revision_minutes} min after your first valid answer. "
        "Latest valid answer before your deadline or poll close counts; "
        "late edits do not affect score.]"
    )
    value = f"{question_text}{instructions}"
    if len(value) > 300:
        raise HTTPException(
            422,
            "Question text plus required timing instructions must fit Telegram's "
            "300-character poll question limit.",
        )
    return value


def _future_close_time(value: datetime, time_zone: str) -> datetime:
    closes_at = resolve_closes_at(value, time_zone)
    _require_future(closes_at)
    return closes_at


def _require_future(closes_at: datetime) -> None:
    if closes_at <= datetime.now(UTC):
        raise HTTPException(422, "closes_at must be in the future.")


def _validate_challenge_day(
    challenge_date: date, closes_at: datetime, time_zone: str
) -> None:
    """Keep the configured close deadline on the challenge's local calendar day."""
    try:
        zone = ZoneInfo(time_zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise HTTPException(422, "A valid IANA time_zone is required.") from None
    if closes_at.astimezone(zone).date() != challenge_date:
        raise HTTPException(
            422, "closes_at must fall on the challenge_date in the selected time_zone."
        )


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
