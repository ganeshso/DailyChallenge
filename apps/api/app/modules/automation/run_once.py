"""Run one disabled-by-default pass over existing durable lifecycle services."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import func, or_, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.database import get_automation_session_factory
from app.modules.automation import runtime
from app.modules.automation.cursors import (
    advance_candidate_cursor,
    rotating_candidate_page,
)
from app.modules.automation.models import AutomationStageCursor
from app.modules.automation.runtime import (
    AutomationDeadlineReached,
    begin_run_window,
    end_run_window,
)
from app.modules.challenges.models import Challenge
from app.modules.challenges.schedule_models import ChallengePublicationSchedule
from app.modules.challenges.scheduling import publish_due_schedules
from app.modules.messaging.dispatcher import dispatch_telegram_outbox_events
from app.modules.messaging.finalization_service import finalize_due_response_evidence
from app.modules.messaging.identity_service import process_private_start_claim
from app.modules.messaging.inbound_repository import claim_due_inbound_updates
from app.modules.messaging.lifecycle_service import process_poll_state_claim
from app.modules.messaging.models import MessagingInboundUpdate
from app.modules.messaging.providers.telegram import TelegramMessagingProvider
from app.modules.messaging.response_service import process_poll_answer_claim
from app.modules.messaging.telegram_client import TelegramBotClient
from app.modules.scoring.services import settle_challenge

RUN_LOCK_KEY = "daily-challenge:automation:run-once"
START_BUDGET_SECONDS = 45
PASS_BUDGET_SECONDS = 50
PUBLICATION_START_BUDGET_SECONDS = 25
INBOUND_CANDIDATES_PER_KIND = 25
INBOUND_TERMINAL_LIMIT = 75
FINALIZATION_LIMIT = 50
SETTLEMENT_CANDIDATES_PER_PASS = 50
SETTLEMENTS_PER_PASS = 10
OUTBOX_FAMILIES = ("publication", "closure", "group", "private", "other")


def _settlement_candidates(sessions: sessionmaker[Session]) -> list:
    """Read a durable fair page of closed challenges with current human grants."""
    return rotating_candidate_page(
        sessions,
        stage_key="settlement",
        candidate_key=Challenge.id,
        statement=(
            select(Challenge.id)
            .join(
                ChallengePublicationSchedule,
                ChallengePublicationSchedule.challenge_id == Challenge.id,
            )
            .where(
                Challenge.status == "closed",
                ChallengePublicationSchedule.status == "published",
                ChallengePublicationSchedule.automation_authorized_at.is_not(None),
                ChallengePublicationSchedule.automation_authorized_by_user_profile_id.is_not(
                    None
                ),
                ChallengePublicationSchedule.automation_authorized_version
                == ChallengePublicationSchedule.version,
                ChallengePublicationSchedule.approved_version
                == ChallengePublicationSchedule.version,
                ChallengePublicationSchedule.automation_revoked_at.is_(None),
            )
            .order_by(Challenge.id)
        ),
        limit=SETTLEMENT_CANDIDATES_PER_PASS,
        advance=False,
    )


def _settle_due_challenges(
    sessions: sessionmaker[Session],
    *,
    should_continue: Callable[[], bool] | None = None,
) -> StageResult:
    candidates = _settlement_candidates(sessions)
    processed = failed = successful = 0
    for challenge_id in candidates:
        if (
            processed >= SETTLEMENT_CANDIDATES_PER_PASS
            or successful >= SETTLEMENTS_PER_PASS
            or (should_continue is not None and not should_continue())
        ):
            break
        created = False
        try:
            runtime.check_statement_window()
            with sessions() as session:
                grantor_id = session.scalar(
                    select(
                        ChallengePublicationSchedule.automation_authorized_by_user_profile_id
                    ).where(ChallengePublicationSchedule.challenge_id == challenge_id)
                )
                if grantor_id is None:
                    session.rollback()
                    failed += 1
                else:
                    settlement = settle_challenge(
                        session,
                        None,
                        challenge_id,
                        automation_profile_id=grantor_id,
                    )
                    created = settlement.created
        except HTTPException as error:
            if error.status_code not in {403, 404, 409}:
                raise
            failed += 1
        if created:
            successful += 1
        # Expected domain/authorization failures are rolled back by the service.
        # Persistence and deadline errors escape, so uncertain work is not saved.
        with sessions() as session:
            runtime.check_statement_window()
            advance_candidate_cursor(session, "settlement", challenge_id)
            session.commit()
        processed += 1
    return StageResult("settlement", successful, failed)


def _inbound_candidate_page(
    sessions: sessionmaker[Session], *, provider_account_id: str, event_kind: str
) -> list:
    """Rotate through due inbox keys so retained quarantine rows cannot starve work."""
    now = func.clock_timestamp()
    return rotating_candidate_page(
        sessions,
        stage_key=f"inbound:{event_kind}",
        candidate_key=MessagingInboundUpdate.id,
        statement=(
            select(MessagingInboundUpdate.id).where(
                MessagingInboundUpdate.provider == "telegram",
                MessagingInboundUpdate.provider_account_id == provider_account_id,
                MessagingInboundUpdate.event_kind == event_kind,
                or_(
                    (MessagingInboundUpdate.status == "pending")
                    & (MessagingInboundUpdate.available_at <= now),
                    (MessagingInboundUpdate.status == "processing")
                    & (MessagingInboundUpdate.lease_expires_at <= now),
                    (MessagingInboundUpdate.status == "quarantined")
                    & (
                        MessagingInboundUpdate.last_error_code
                        == "poll_response_stale_evidence_preserved"
                    ),
                ),
            )
        ),
        limit=INBOUND_CANDIDATES_PER_KIND,
        advance=False,
    )


@dataclass(frozen=True, slots=True)
class StageResult:
    """Small sanitized stage result suitable for command output."""

    stage: str
    processed: int
    failed: int = 0


@dataclass(frozen=True, slots=True)
class RunResult:
    """Sanitized result from one invocation."""

    run_id: str
    status: str
    stages: tuple[StageResult, ...] = ()


def _acquire_run_lock(sessions: sessionmaker[Session]) -> Connection | None:
    """Hold a connection-scoped lock without holding a database transaction."""
    session = sessions()
    engine = session.get_bind()
    session.close()
    if not sqlalchemy_event.contains(engine, "before_cursor_execute", _guard_deadline):
        sqlalchemy_event.listen(engine, "before_cursor_execute", _guard_deadline)
    connection = engine.connect()
    try:
        acquired = connection.execute(
            text("SELECT pg_try_advisory_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": RUN_LOCK_KEY},
        ).scalar_one()
        connection.commit()
    except Exception:
        try:
            connection.invalidate()
        finally:
            connection.close()
        raise
    if not acquired:
        connection.close()
        return None
    return connection


def _guard_deadline(_connection, _cursor, _statement, _parameters, _context, _many):
    runtime.check_statement_window()


def _release_run_lock(connection: Connection, deadline_token) -> None:
    """Disable deadline hooks, confirm unlock, and discard uncertain sessions."""
    end_run_window(deadline_token)
    try:
        released = connection.execute(
            text("SELECT pg_advisory_unlock(hashtextextended(:lock_key, 0))"),
            {"lock_key": RUN_LOCK_KEY},
        ).scalar_one()
        if released is not True:
            raise RuntimeError("automation_lock_release_unconfirmed")
        connection.commit()
    except Exception:
        # A pooled session lock survives rollback. Discarding the physical
        # connection makes PostgreSQL release it before the pool can reuse it.
        try:
            connection.invalidate()
        except SQLAlchemyError:
            pass
    finally:
        connection.close()


def _stage_allowed(started: float, now: Callable[[], float]) -> bool:
    return now() - started < START_BUDGET_SECONDS


def run_pass(
    settings: Settings,
    sessions: sessionmaker[Session],
    *,
    monotonic: Callable[[], float] = time.monotonic,
) -> RunResult:
    """Run publication, inbound, lifecycle, settlement, then outbox stages."""
    run_id = str(uuid4())
    if not settings.automation_enabled:
        return RunResult(run_id, "disabled")
    if settings.telegram_webhook_bot_id is None:
        return RunResult(run_id, "configuration_missing")

    started = monotonic()
    deadline_token = begin_run_window(started)
    lock_connection: Connection | None = None
    results: list[StageResult] = []
    provider_account_id = str(settings.telegram_webhook_bot_id)
    try:
        lock_connection = _acquire_run_lock(sessions)
        if lock_connection is None:
            return RunResult(run_id, "already_running")

        if _stage_allowed(started, monotonic):
            with sessions() as session:
                publication = publish_due_schedules(
                    session,
                    settings=settings.model_copy(
                        update={"telegram_timeout_seconds": 5}
                    ),
                    should_continue=lambda: (
                        monotonic() - started < PUBLICATION_START_BUDGET_SECONDS
                    ),
                )
            results.append(
                StageResult("publication", publication.published, publication.failed)
            )

        terminal_work = 0
        inbound_stages = (
            ("identity_proof", "private_identity_start"),
            ("poll_answer", "poll_answer"),
            ("poll_state", "poll_state"),
        )
        for stage_name, event_kind in inbound_stages:
            if (
                not _stage_allowed(started, monotonic)
                or terminal_work >= INBOUND_TERMINAL_LIMIT
            ):
                break
            candidate_ids = _inbound_candidate_page(
                sessions,
                provider_account_id=provider_account_id,
                event_kind=event_kind,
            )
            if not _stage_allowed(started, monotonic):
                break
            claims = claim_due_inbound_updates(
                sessions,
                provider_account_id=provider_account_id,
                limit=min(
                    INBOUND_CANDIDATES_PER_KIND, INBOUND_TERMINAL_LIMIT - terminal_work
                ),
                lease_seconds=settings.telegram_inbound_claim_lease_seconds,
                event_kind=event_kind,
                candidate_ids=candidate_ids,
            )
            candidate_order = {
                candidate_id: index for index, candidate_id in enumerate(candidate_ids)
            }
            claims = sorted(claims, key=lambda claim: candidate_order[claim.update_id])
            processed = failed = 0
            for claim in claims:
                if not _stage_allowed(started, monotonic):
                    break
                if event_kind == "private_identity_start":
                    owned = process_private_start_claim(sessions, settings, claim)
                elif event_kind == "poll_answer":
                    owned = process_poll_answer_claim(
                        sessions, settings, claim
                    ).claim_owned
                else:
                    owned = process_poll_state_claim(
                        sessions, claim, provider_account_id=provider_account_id
                    )
                with sessions() as session:
                    advance_candidate_cursor(
                        session,
                        f"inbound:{event_kind}",
                        claim.update_id,
                    )
                    session.commit()
                processed += int(owned)
                failed += int(not owned)
            terminal_work += processed + failed
            results.append(StageResult(stage_name, processed, failed))

        if _stage_allowed(started, monotonic):
            finalized = finalize_due_response_evidence(
                sessions,
                provider_account_id=provider_account_id,
                limit=FINALIZATION_LIMIT,
                max_associations=25,
                max_participant_rows=200,
                should_continue=lambda: _stage_allowed(started, monotonic),
            )
            results.append(StageResult("finalization", finalized))

        if _stage_allowed(started, monotonic):
            results.append(
                _settle_due_challenges(
                    sessions,
                    should_continue=lambda: _stage_allowed(started, monotonic),
                )
            )

        if _stage_allowed(started, monotonic) and settings.telegram_enabled:
            client = TelegramBotClient(
                settings.model_copy(update={"telegram_timeout_seconds": 5})
            )
            client.ensure_configured()
            provider = TelegramMessagingProvider(settings, sessions, client)
            # Persist family continuation independently of delivery outcome. Each
            # pass starts at the next family, so blocked families cannot monopolize.
            with sessions() as session:
                cursor = session.get(AutomationStageCursor, "outbox:family")
                last_family = cursor.last_candidate_id if cursor else None
                start_index = (
                    (OUTBOX_FAMILIES.index(last_family) + 1)
                    if last_family in OUTBOX_FAMILIES
                    else 0
                )
                family_order = (
                    OUTBOX_FAMILIES[start_index:] + OUTBOX_FAMILIES[:start_index]
                )
                next_family = family_order[0]
                advance_candidate_cursor(session, "outbox:family", next_family)
                session.commit()
            delivered = dispatch_telegram_outbox_events(
                sessions,
                provider,
                max_candidates_per_family=100,
                max_provider_attempts=1,
                family_order=family_order,
            )
            results.append(StageResult("outbox", delivered))

        if monotonic() - started > PASS_BUDGET_SECONDS:
            return RunResult(run_id, "budget_exceeded", tuple(results))
        return RunResult(run_id, "completed", tuple(results))
    except AutomationDeadlineReached:
        return RunResult(run_id, "deadline", tuple(results))
    except Exception:
        return RunResult(run_id, "failed", tuple(results))
    finally:
        if lock_connection is not None:
            _release_run_lock(lock_connection, deadline_token)
        else:
            end_run_window(deadline_token)


def main(argv: Sequence[str] | None = None) -> int:
    """Invoke exactly one automation pass and exit."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        print("This command accepts no arguments.", file=sys.stderr)
        return 2
    settings = get_settings()
    if not settings.automation_enabled:
        print("Automation is disabled.")
        return 0
    try:
        sessions = get_automation_session_factory(settings)
        result = run_pass(settings, sessions)
    except (SQLAlchemyError, ValueError):
        print("Automation failed (configuration_or_database_error).", file=sys.stderr)
        return 1
    print(
        f"Automation {result.status}; run={result.run_id}; "
        + ", ".join(
            f"{stage.stage}:{stage.processed}/{stage.failed}" for stage in result.stages
        )
    )
    return 0 if result.status in {"completed", "disabled", "already_running"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
