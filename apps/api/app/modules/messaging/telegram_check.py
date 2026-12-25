"""Manually invoked, sanitized Telegram bot connectivity command."""

import sys
from collections.abc import Sequence

from app.core.config import get_settings
from app.modules.messaging.errors import MessagingProviderError
from app.modules.messaging.telegram_client import verify_telegram_connectivity


def main(argv: Sequence[str] | None = None) -> int:
    """Verify Telegram connectivity without accepting credentials as arguments."""
    arguments = sys.argv[1:] if argv is None else argv
    if arguments:
        print("This command accepts no arguments.", file=sys.stderr)
        return 2
    try:
        result = verify_telegram_connectivity(get_settings())
    except MessagingProviderError as error:
        print(f"Telegram connectivity failed: {error.code.value}.", file=sys.stderr)
        return 1
    except Exception:
        # Settings/transport diagnostics may contain deployment-specific values.
        print("Telegram connectivity failed: configuration_error.", file=sys.stderr)
        return 1
    print(
        f"Telegram connectivity verified (bot id: {result.bot_id}, "
        f"username: {result.username})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
