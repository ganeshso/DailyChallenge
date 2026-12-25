"""One-shot handler for private identity proofs; poll answers remain unclaimed."""

import sys
from collections.abc import Sequence

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.modules.messaging.identity_service import process_private_start_claim
from app.modules.messaging.inbound_repository import (
    claim_due_inbound_updates,
)


def main(argv: Sequence[str] | None = None) -> int:
    """Consume due private start proofs without claiming poll-answer rows."""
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
    except SQLAlchemyError as error:
        print(f"Inbound claim failed ({type(error).__name__}).", file=sys.stderr)
        return 1
    except Exception as error:
        print(f"Inbound claim failed ({type(error).__name__}).", file=sys.stderr)
        return 1

    print(f"Processed {len(claims)} private identity update(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
