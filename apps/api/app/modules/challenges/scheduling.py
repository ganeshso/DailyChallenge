"""Authorized staff management for publication schedules."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.challenges import repository
from app.modules.challenges import services as challenge_services
from app.modules.challenges.models import Challenge
from app.modules.challenges.schedule_models import (
    ChallengePublicationSchedule,
    ChallengeScheduleAuthorizationEvent,
)
from app.modules.challenges.schedule_schemas import (
    PublicationScheduleCreate,
    PublicationScheduleReapproval,
    PublicationScheduleResponse,
    PublicationScheduleUpdate,
)
from app.modules.challenges.services import (
    _lock_publication_context,
    _require_group_access,
)
from app.modules.challenges.timezones import resolve_closes_at
from app.modules.messaging.telegram_client import TelegramTransport
from app.modules.telegram_groups.models import TelegramGroupMapping
from app.modules.telegram_groups.services import _verify_destination
from app.modules.users.services import ActiveUserProfile

MAX_PUBLICATION_CANDIDATES = 100
MAX_PUBLICATIONS_PER_PASS = 10


@dataclass(frozen=True, slots=True)
class PublicationPassSummary:
    """Sanitized counts from one bounded due-publication pass."""

    scanned: int
    published: int
    expired: int
    held: int
    failed: int


def create_schedule(
    session: Session,
    current: ActiveUserProfile,
    challenge_id: UUID,
    data: PublicationScheduleCreate,
) -> PublicationScheduleResponse:
    """Create and approve an explicit schedule for an eligible draft."""
    try:
        challenge = _locked_challenge_context(session, current, challenge_id)
        if challenge.status != "draft":
            raise HTTPException(409, "Only draft challenges can be scheduled.")
        if session.get(ChallengePublicationSchedule, challenge_id) is not None:
            raise HTTPException(409, "A publication schedule already exists.")
        scheduled_for = _scheduled_instant(
            challenge, data.local_publication_time, data.time_zone
        )
        now = datetime.now(UTC)
        if scheduled_for <= now:
            raise HTTPException(422, "Publication time must be in the future.")
        schedule = ChallengePublicationSchedule(
            challenge_id=challenge.id,
            scheduled_for=scheduled_for,
            local_publication_time=data.local_publication_time,
            time_zone=data.time_zone,
            missed_publication_grace_minutes=data.missed_publication_grace_minutes,
            status="scheduled",
            version=1,
            approved_version=1,
            approved_resource_snapshot=_resource_snapshot(challenge),
            approved_by_user_profile_id=current.profile.id,
            approved_at=now,
            automation_authorized_by_user_profile_id=(
                current.profile.id if data.authorize_automation else None
            ),
            automation_authorized_at=now if data.authorize_automation else None,
            automation_authorized_version=1 if data.authorize_automation else None,
        )
        session.add(schedule)
        _record_authorization_event(
            session,
            schedule,
            "schedule_approved",
            current.profile.id,
            approved_resource_snapshot=schedule.approved_resource_snapshot,
        )
        if data.authorize_automation:
            _record_authorization_event(
                session, schedule, "automation_authorized", current.profile.id
            )
        session.commit()
        session.refresh(schedule)
        return PublicationScheduleResponse.model_validate(schedule)
    except HTTPException:
        session.rollback()
        raise
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "A publication schedule already exists.") from None
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def get_schedule(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> PublicationScheduleResponse:
    """Read a schedule after checking access to its challenge group."""
    try:
        challenge = repository.get_challenge(session, challenge_id)
        if challenge is None:
            raise _not_found()
        _require_group_access(
            current, repository.get_group(session, challenge.learning_group_id)
        )
        schedule = session.get(ChallengePublicationSchedule, challenge_id)
        if schedule is None:
            raise HTTPException(404, "Publication schedule not found.")
        return PublicationScheduleResponse.model_validate(schedule)
    except HTTPException:
        raise
    except SQLAlchemyError:
        raise _unavailable() from None


def update_schedule(
    session: Session,
    current: ActiveUserProfile,
    challenge_id: UUID,
    data: PublicationScheduleUpdate,
) -> PublicationScheduleResponse:
    """Change schedule controls and invalidate its previous approval."""
    try:
        challenge = _locked_challenge_for_state(session, current, challenge_id)
        schedule = _locked_schedule(session, challenge_id)
        _require_editable(schedule)
        if challenge.status != "draft":
            raise HTTPException(409, "Only draft challenges can change schedules.")
        changes = data.model_dump(exclude_unset=True)
        if not changes or any(value is None for value in changes.values()):
            raise HTTPException(422, "Provide at least one non-null schedule field.")
        schedule.local_publication_time = changes.get(
            "local_publication_time", schedule.local_publication_time
        )
        schedule.time_zone = changes.get("time_zone", schedule.time_zone)
        schedule.missed_publication_grace_minutes = changes.get(
            "missed_publication_grace_minutes",
            schedule.missed_publication_grace_minutes,
        )
        schedule.scheduled_for = _scheduled_instant(
            challenge, schedule.local_publication_time, schedule.time_zone
        )
        schedule.version += 1
        schedule.status = "needs_reapproval"
        _revoke_grant(session, schedule, current.profile.id)
        session.commit()
        session.refresh(schedule)
        return PublicationScheduleResponse.model_validate(schedule)
    except HTTPException:
        session.rollback()
        raise
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def reapprove_schedule(
    session: Session,
    current: ActiveUserProfile,
    challenge_id: UUID,
    data: PublicationScheduleReapproval,
) -> PublicationScheduleResponse:
    """Approve the current schedule version and draft resource snapshot."""
    try:
        challenge = _locked_challenge_context(session, current, challenge_id)
        schedule = _locked_schedule(session, challenge_id)
        if schedule.status in {"cancelled", "published", "expired"}:
            raise HTTPException(409, "This publication schedule cannot be reapproved.")
        scheduled_for = _scheduled_instant(
            challenge, schedule.local_publication_time, schedule.time_zone
        )
        if scheduled_for <= datetime.now(UTC):
            raise HTTPException(422, "Publication time must be in the future.")
        schedule.scheduled_for = scheduled_for
        schedule.approved_resource_snapshot = _resource_snapshot(challenge)
        schedule.approved_version = schedule.version
        schedule.approved_by_user_profile_id = current.profile.id
        now = datetime.now(UTC)
        schedule.approved_at = now
        schedule.status = "scheduled"
        _record_authorization_event(
            session,
            schedule,
            "schedule_approved",
            current.profile.id,
            approved_resource_snapshot=schedule.approved_resource_snapshot,
        )
        if data.authorize_automation:
            _revoke_grant(session, schedule, current.profile.id)
            schedule.automation_authorized_by_user_profile_id = current.profile.id
            schedule.automation_authorized_at = now
            schedule.automation_authorized_version = schedule.version
            schedule.automation_revoked_at = None
            _record_authorization_event(
                session, schedule, "automation_authorized", current.profile.id
            )
        else:
            _revoke_grant(session, schedule, current.profile.id)
        session.commit()
        session.refresh(schedule)
        return PublicationScheduleResponse.model_validate(schedule)
    except HTTPException:
        session.rollback()
        raise
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def pause_schedule(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> PublicationScheduleResponse:
    return _change_state(session, current, challenge_id, "paused", {"scheduled"})


def resume_schedule(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> PublicationScheduleResponse:
    return _change_state(session, current, challenge_id, "scheduled", {"paused"})


def cancel_schedule(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> PublicationScheduleResponse:
    try:
        challenge = _locked_challenge_for_state(session, current, challenge_id)
        schedule = _locked_schedule(session, challenge_id)
        if challenge.status != "draft" or schedule.status in {"published", "expired"}:
            raise HTTPException(409, "Only an unpublished schedule can be cancelled.")
        schedule.status = "cancelled"
        schedule.version += 1
        _revoke_grant(session, schedule, current.profile.id)
        session.commit()
        session.refresh(schedule)
        return PublicationScheduleResponse.model_validate(schedule)
    except HTTPException:
        session.rollback()
        raise
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def revoke_automation_authorization(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> PublicationScheduleResponse:
    try:
        _locked_challenge_for_state(session, current, challenge_id)
        schedule = _locked_schedule(session, challenge_id)
        if (
            schedule.automation_authorized_by_user_profile_id is None
            or schedule.automation_revoked_at
        ):
            raise HTTPException(409, "No active automation authorization exists.")
        _revoke_grant(session, schedule, current.profile.id)
        session.commit()
        session.refresh(schedule)
        return PublicationScheduleResponse.model_validate(schedule)
    except HTTPException:
        session.rollback()
        raise
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def invalidate_schedule_for_challenge_change(
    session: Session, challenge_id: UUID, actor_id: UUID
) -> None:
    """Mark an existing approval stale while caller holds challenge row lock."""
    schedule = session.scalar(
        select(ChallengePublicationSchedule)
        .where(ChallengePublicationSchedule.challenge_id == challenge_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if schedule is None or schedule.status in {"cancelled", "published", "expired"}:
        return
    schedule.version += 1
    schedule.status = "needs_reapproval"
    _revoke_grant(session, schedule, actor_id)


def publish_due_schedules(
    session: Session,
    *,
    transport: TelegramTransport | None = None,
    now: datetime | None = None,
    should_continue: Callable[[], bool] | None = None,
    settings: Settings | None = None,
) -> PublicationPassSummary:
    """Run one bounded scheduled-publication pass; no actor identity is accepted."""
    from app.modules.challenges.models import Challenge

    sampled_now = now or datetime.now(UTC)
    candidates = list(
        session.execute(
            select(
                ChallengePublicationSchedule.challenge_id,
                ChallengePublicationSchedule.version,
            )
            .join(Challenge, Challenge.id == ChallengePublicationSchedule.challenge_id)
            .where(
                ChallengePublicationSchedule.status.in_(
                    ("scheduled", "paused", "needs_reapproval")
                ),
                ChallengePublicationSchedule.scheduled_for <= sampled_now,
            )
            .order_by(
                ChallengePublicationSchedule.last_checked_at.asc().nulls_first(),
                ChallengePublicationSchedule.scheduled_for,
                ChallengePublicationSchedule.challenge_id,
            )
            .limit(MAX_PUBLICATION_CANDIDATES)
        ).all()
    )
    session.rollback()
    published = expired = held = failed = scanned = 0
    for challenge_id, version in candidates:
        if should_continue is not None and not should_continue():
            break
        if published >= MAX_PUBLICATIONS_PER_PASS:
            break
        scanned += 1
        try:
            touched = session.execute(
                update(ChallengePublicationSchedule)
                .where(
                    ChallengePublicationSchedule.challenge_id == challenge_id,
                    ChallengePublicationSchedule.status.in_(
                        ("scheduled", "paused", "needs_reapproval")
                    ),
                    ChallengePublicationSchedule.version == version,
                )
                .values(last_checked_at=sampled_now)
            ).rowcount
            session.commit()
            if not touched:
                held += 1
                continue
            schedule = session.get(ChallengePublicationSchedule, challenge_id)
            challenge = repository.get_challenge(session, challenge_id)
            if schedule is None or challenge is None or schedule.version != version:
                session.rollback()
                held += 1
                continue
            if _schedule_expired(schedule, challenge, sampled_now):
                changed = session.execute(
                    update(ChallengePublicationSchedule)
                    .where(
                        ChallengePublicationSchedule.challenge_id == challenge_id,
                        ChallengePublicationSchedule.status.in_(
                            ("scheduled", "paused", "needs_reapproval")
                        ),
                        ChallengePublicationSchedule.version == version,
                    )
                    .values(status="expired")
                ).rowcount
                session.commit()
                expired += bool(changed)
                continue
            if schedule.status != "scheduled":
                held += 1
                session.rollback()
                continue
            mapping = session.scalar(
                select(TelegramGroupMapping).where(
                    TelegramGroupMapping.learning_group_id
                    == challenge.learning_group_id
                )
            )
            automation_profile_id = schedule.automation_authorized_by_user_profile_id
            mapping_values = (
                None
                if mapping is None
                else (
                    mapping.id,
                    mapping.telegram_chat_id,
                    mapping.updated_at,
                    mapping.registration_status,
                )
            )
            session.rollback()
            if (
                mapping_values is None
                or mapping_values[3] != "active"
                or automation_profile_id is None
            ):
                held += 1
                continue
            if should_continue is not None and not should_continue():
                break
            try:
                if settings is None:
                    _verify_destination(mapping_values[1], transport)
                else:
                    _verify_destination(mapping_values[1], transport, settings=settings)
            except HTTPException:
                held += 1
                continue
            if should_continue is not None and not should_continue():
                break
            challenge_services.publish_scheduled_challenge(
                session,
                challenge_id=challenge_id,
                expected_schedule_version=version,
                automation_profile_id=automation_profile_id,
                mapping_id=mapping_values[0],
                telegram_chat_id=mapping_values[1],
                mapping_updated_at=mapping_values[2],
            )
            published += 1
        except SQLAlchemyError:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            failed += 1
    return PublicationPassSummary(
        scanned=scanned,
        published=published,
        expired=expired,
        held=held,
        failed=failed,
    )


def _schedule_expired(
    schedule: ChallengePublicationSchedule, challenge: Challenge, now: datetime
) -> bool:
    if now > schedule.scheduled_for + timedelta(
        minutes=schedule.missed_publication_grace_minutes
    ):
        return True
    try:
        zone = ZoneInfo(schedule.time_zone)
    except (ValueError, ZoneInfoNotFoundError):
        return True
    return now.astimezone(zone).date() > challenge.challenge_date


def _change_state(
    session: Session,
    current: ActiveUserProfile,
    challenge_id: UUID,
    target: str,
    allowed: set[str],
) -> PublicationScheduleResponse:
    try:
        challenge = _locked_challenge_for_state(session, current, challenge_id)
        schedule = _locked_schedule(session, challenge_id)
        if schedule.status not in allowed:
            raise HTTPException(
                409, "Publication schedule state does not allow this action."
            )
        if target == "scheduled" and _schedule_expired(
            schedule, challenge, datetime.now(UTC)
        ):
            schedule.status = "expired"
            session.commit()
            session.refresh(schedule)
            return PublicationScheduleResponse.model_validate(schedule)
        schedule.status = target
        session.commit()
        session.refresh(schedule)
        return PublicationScheduleResponse.model_validate(schedule)
    except HTTPException:
        session.rollback()
        raise
    except SQLAlchemyError:
        session.rollback()
        raise _unavailable() from None


def _locked_challenge_context(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> Challenge:
    source = repository.get_challenge(session, challenge_id)
    if source is None:
        raise _not_found()
    context = _lock_publication_context(
        session,
        current,
        group_id=source.learning_group_id,
        question_id=source.question_id,
    )
    challenge = repository.get_challenge(session, challenge_id, for_update=True)
    if challenge is None:
        raise _not_found()
    if (
        challenge.learning_group_id != context.challenge_group_id
        or challenge.question_id != context.challenge_question_id
    ):
        raise HTTPException(409, "Challenge changed during validation. Please retry.")
    return challenge


def _locked_challenge_for_state(
    session: Session, current: ActiveUserProfile, challenge_id: UUID
) -> Challenge:
    """Lock group then challenge for pause/cancel/revoke without catalog gating."""
    source = repository.get_challenge(session, challenge_id)
    if source is None:
        raise _not_found()
    original_group_id = source.learning_group_id
    group = repository.get_group(session, original_group_id, for_update=True)
    _require_group_access(current, group)
    challenge = repository.get_challenge(session, challenge_id, for_update=True)
    if challenge is None:
        raise _not_found()
    if challenge.learning_group_id != original_group_id:
        raise HTTPException(409, "Challenge changed during validation. Please retry.")
    return challenge


def _locked_schedule(
    session: Session, challenge_id: UUID
) -> ChallengePublicationSchedule:
    schedule = session.scalar(
        select(ChallengePublicationSchedule)
        .where(ChallengePublicationSchedule.challenge_id == challenge_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if schedule is None:
        raise HTTPException(404, "Publication schedule not found.")
    return schedule


def _resource_snapshot(challenge: Challenge) -> dict[str, object]:
    return {
        "learning_group_id": str(challenge.learning_group_id),
        "question_id": str(challenge.question_id),
        "challenge_date": challenge.challenge_date.isoformat(),
        "challenge_time_zone": challenge.time_zone,
        "closes_at": challenge.closes_at.isoformat(),
        "lifecycle_policy_version": challenge.lifecycle_policy_version,
        "poll_duration_minutes": challenge.poll_duration_minutes,
        "answer_revision_minutes": challenge.answer_revision_minutes,
        "participation_threshold_percent": challenge.participation_threshold_percent,
        "participation_evaluation_delay_minutes": (
            challenge.participation_evaluation_delay_minutes
        ),
        "private_explanation_delay_minutes": (
            challenge.private_explanation_delay_minutes
        ),
        "early_completion_threshold_percent": (
            challenge.early_completion_threshold_percent
        ),
    }


def _scheduled_instant(challenge: Challenge, local_time, time_zone: str) -> datetime:
    try:
        ZoneInfo(time_zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise HTTPException(422, "A valid IANA time_zone is required.") from None
    return resolve_closes_at(
        datetime.combine(challenge.challenge_date, local_time), time_zone
    )


def _require_editable(schedule: ChallengePublicationSchedule) -> None:
    if schedule.status not in {"scheduled", "paused", "needs_reapproval"}:
        raise HTTPException(409, "This publication schedule cannot be modified.")


def _revoke_grant(
    session: Session,
    schedule: ChallengePublicationSchedule,
    actor_id: UUID,
) -> None:
    if schedule.automation_authorized_by_user_profile_id is not None:
        if schedule.automation_revoked_at is not None:
            return
        schedule.automation_revoked_at = datetime.now(UTC)
        _record_authorization_event(session, schedule, "automation_revoked", actor_id)


def _record_authorization_event(
    session: Session,
    schedule: ChallengePublicationSchedule,
    action: str,
    actor_id: UUID,
    *,
    approved_resource_snapshot: dict[str, object] | None = None,
) -> None:
    session.add(
        ChallengeScheduleAuthorizationEvent(
            challenge_id=schedule.challenge_id,
            schedule_version=schedule.version,
            action=action,
            actor_user_profile_id=actor_id,
            approved_resource_snapshot=approved_resource_snapshot,
        )
    )


def _not_found() -> HTTPException:
    return HTTPException(404, "Challenge not found.")


def _unavailable() -> HTTPException:
    return HTTPException(503, "Database is unavailable.")
