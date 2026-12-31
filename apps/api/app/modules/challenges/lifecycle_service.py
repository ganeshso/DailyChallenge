"""Manual lifecycle closure driven by frozen participation and poll time."""

from collections.abc import Callable
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.automation.cursors import (
    advance_candidate_cursor,
    rotating_candidate_page,
)
from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.groups.models import LearningGroup
from app.modules.messaging import repository as outbox_repository
from app.modules.messaging.lifecycle_service import (
    stage_final_group_explanation_if_ready,
)
from app.modules.messaging.models import (
    ChallengeResponseFinalization,
)


def close_due_participation_challenges(
    session_factory: sessionmaker[Session],
    *,
    limit: int = 500,
    candidate_limit: int | None = None,
    should_continue: Callable[[], bool] | None = None,
) -> int:
    """Close expired or early-complete participation-v1 challenges manually."""
    if not 1 <= limit <= 500:
        raise ValueError("invalid_lifecycle_close_limit")
    if candidate_limit is not None and not 1 <= candidate_limit <= 100:
        raise ValueError("invalid_lifecycle_candidate_limit")
    closed_count = 0
    eligible_answered_count = (
        select(func.count(func.distinct(ChallengeResponseFinalization.student_id)))
        .join(
            ChallengeParticipant,
            (
                ChallengeParticipant.challenge_id
                == ChallengeResponseFinalization.challenge_id
            )
            & (
                ChallengeParticipant.student_id
                == ChallengeResponseFinalization.student_id
            ),
        )
        .where(
            ChallengeResponseFinalization.challenge_id == Challenge.id,
            ChallengeResponseFinalization.lifecycle_policy_version
            == "participation-v1",
            ChallengeResponseFinalization.outcome == "answered",
        )
        .correlate(Challenge)
        .scalar_subquery()
    )
    candidate_ids = None
    if candidate_limit is not None:
        candidate_ids = rotating_candidate_page(
            session_factory,
            stage_key="closure",
            candidate_key=Challenge.id,
            statement=select(Challenge.id).where(
                Challenge.lifecycle_policy_version == "participation-v1",
                Challenge.status == "published",
                or_(
                    Challenge.closes_at <= func.clock_timestamp(),
                    eligible_answered_count
                    >= Challenge.early_completion_required_count,
                ),
            ),
            limit=candidate_limit,
            advance=False,
        )
        if should_continue is not None and not should_continue():
            return 0
    with session_factory() as session:
        candidate_rows = session.execute(
            select(Challenge.id, Challenge.learning_group_id)
            .where(
                *(
                    [Challenge.id.in_(candidate_ids)]
                    if candidate_ids is not None
                    else []
                ),
                Challenge.lifecycle_policy_version == "participation-v1",
                Challenge.status == "published",
                or_(
                    Challenge.closes_at <= func.clock_timestamp(),
                    eligible_answered_count
                    >= Challenge.early_completion_required_count,
                ),
            )
            .order_by(Challenge.id)
            .limit(candidate_limit or limit)
        ).all()
        if not candidate_rows:
            return 0

        group_ids = {group_id for _challenge_id, group_id in candidate_rows}
        session.scalars(
            select(LearningGroup)
            .where(LearningGroup.id.in_(group_ids))
            .order_by(LearningGroup.id)
            .with_for_update()
        ).all()
        challenge_rows = session.scalars(
            select(Challenge)
            .where(
                Challenge.id.in_([challenge_id for challenge_id, _ in candidate_rows]),
                Challenge.lifecycle_policy_version == "participation-v1",
                Challenge.status == "published",
            )
            .order_by(Challenge.learning_group_id, Challenge.id)
            .execution_options(populate_existing=True)
            .with_for_update(skip_locked=True)
        ).all()
        if candidate_limit is not None:
            candidate_order = {
                challenge_id: index
                for index, challenge_id in enumerate(candidate_ids or [])
            }
            challenge_rows.sort(key=lambda challenge: candidate_order[challenge.id])
        now = session.scalar(select(func.clock_timestamp()))
        for challenge in challenge_rows:
            if closed_count >= limit:
                break
            if should_continue is not None and not should_continue():
                break
            answered_count = session.scalar(
                select(
                    func.count(func.distinct(ChallengeResponseFinalization.student_id))
                )
                .join(
                    ChallengeParticipant,
                    (
                        ChallengeParticipant.challenge_id
                        == ChallengeResponseFinalization.challenge_id
                    )
                    & (
                        ChallengeParticipant.student_id
                        == ChallengeResponseFinalization.student_id
                    ),
                )
                .where(
                    ChallengeResponseFinalization.challenge_id == challenge.id,
                    ChallengeResponseFinalization.lifecycle_policy_version
                    == "participation-v1",
                    ChallengeResponseFinalization.outcome == "answered",
                )
            )
            early_completion_reached = (
                challenge.early_completion_required_count is not None
                and answered_count >= challenge.early_completion_required_count
            )
            if now < challenge.closes_at and not early_completion_reached:
                if candidate_limit is not None:
                    advance_candidate_cursor(session, "closure", challenge.id)
                continue
            close_published_challenge_in_session(session, challenge, closed_at=now)
            closed_count += 1
            if candidate_limit is not None:
                advance_candidate_cursor(session, "closure", challenge.id)
        session.commit()
    return closed_count


def close_published_challenge_in_session(
    session: Session, challenge: Challenge, *, closed_at: datetime
) -> bool:
    """Apply the already-authorized lifecycle transition and handoff checks."""
    if challenge.status != "published":
        return False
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
            "learning_group_id": str(challenge.learning_group_id),
        },
    )
    stage_final_group_explanation_if_ready(session, challenge)
    return True
