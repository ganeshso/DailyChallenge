"""Explicit operator entry point for Telegram outbox delivery."""

import sys
from collections.abc import Sequence

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.modules.messaging.dispatcher import dispatch_telegram_outbox_events
from app.modules.messaging.errors import MessagingProviderError
from app.modules.messaging.providers.telegram import TelegramMessagingProvider
from app.modules.messaging.telegram_client import TelegramBotClient


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch due Telegram events once; never runs at application startup."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        print("This command accepts no arguments.", file=sys.stderr)
        return 2

    settings = get_settings()
    client = TelegramBotClient(settings)
    try:
        client.ensure_configured()
    except MessagingProviderError as error:
        print(f"Telegram dispatch failed: {error.code.value}.", file=sys.stderr)
        return 1

    sessions = get_session_factory(settings)
    provider = TelegramMessagingProvider(settings, sessions, client)
    try:
        processed = dispatch_telegram_outbox_events(sessions, provider)
    except MessagingProviderError as error:
        print(f"Telegram dispatch failed: {error.code.value}.", file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print("Telegram dispatch failed: database_unavailable.", file=sys.stderr)
        return 1
    except Exception:
        print(
            "Telegram dispatch stopped; an in-flight event may need reconciliation.",
            file=sys.stderr,
        )
        return 1
    print(f"Telegram dispatch processed {processed} event(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
