"""One-shot identity intake and atomic challenge-response processing."""

import sys
from collections.abc import Sequence

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.modules.messaging.finalization_service import finalize_due_response_evidence
from app.modules.messaging.identity_service import process_private_start_claim
from app.modules.messaging.inbound_repository import (
    claim_due_inbound_updates,
)
from app.modules.messaging.lifecycle_service import process_poll_state_claim
from app.modules.messaging.response_service import process_poll_answer_claim


def main(argv: Sequence[str] | None = None) -> int:
    """Consume private starts and persist validated poll responses."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        print("This command accepts no arguments.", file=sys.stderr)
        return 2

    settings = get_settings()
    if settings.telegram_webhook_bot_id is None:
        print("Inbound Telegram bot identity is not configured.", file=sys.stderr)
        return 1
    try:
        sessions = get_session_factory(settings)
        claims = claim_due_inbound_updates(
            sessions,
            provider_account_id=str(settings.telegram_webhook_bot_id),
            limit=100,
            lease_seconds=settings.telegram_inbound_claim_lease_seconds,
            event_kind="private_identity_start",
        )
        for claim in claims:
            if not process_private_start_claim(sessions, settings, claim):
                print(
                    "Inbound claim ownership changed before handoff.",
                    file=sys.stderr,
                )
                return 1
        poll_claims = claim_due_inbound_updates(
            sessions,
            provider_account_id=str(settings.telegram_webhook_bot_id),
            limit=100,
            lease_seconds=settings.telegram_inbound_claim_lease_seconds,
            event_kind="poll_answer",
        )
        responses_saved = 0
        stale_responses = 0
        for claim in poll_claims:
            result = process_poll_answer_claim(sessions, settings, claim)
            if not result.claim_owned:
                print(
                    "Inbound poll claim ownership changed before resolution.",
                    file=sys.stderr,
                )
                return 1
            if result.disposition == "accepted":
                responses_saved += 1
            elif result.disposition == "stale":
                stale_responses += 1
        poll_state_claims = claim_due_inbound_updates(
            sessions,
            provider_account_id=str(settings.telegram_webhook_bot_id),
            limit=100,
            lease_seconds=settings.telegram_inbound_claim_lease_seconds,
            event_kind="poll_state",
        )
        for claim in poll_state_claims:
            if not process_poll_state_claim(
                sessions,
                claim,
                provider_account_id=str(settings.telegram_webhook_bot_id),
            ):
                print(
                    "Inbound poll-state claim ownership changed before handoff.",
                    file=sys.stderr,
                )
                return 1
        finalizations_saved = finalize_due_response_evidence(
            sessions,
            provider_account_id=str(settings.telegram_webhook_bot_id),
            limit=500,
        )
    except SQLAlchemyError as error:
        print(f"Inbound claim failed ({type(error).__name__}).", file=sys.stderr)
        return 1
    except Exception as error:
        print(f"Inbound claim failed ({type(error).__name__}).", file=sys.stderr)
        return 1

    print(
        f"Processed {len(claims)} private identity update(s); persisted "
        f"{responses_saved} poll response(s), ignored "
        f"{stale_responses} stale update(s); finalized "
        f"{finalizations_saved} participant response(s)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
