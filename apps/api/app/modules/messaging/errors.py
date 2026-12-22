"""Sanitized provider-independent delivery failures."""

from enum import StrEnum
from math import isfinite


class MessagingErrorCode(StrEnum):
    TEMPORARY_FAILURE = "temporary_failure"
    RATE_LIMITED = "rate_limited"
    PERMANENT_FAILURE = "permanent_failure"
    CONFIGURATION_ERROR = "configuration_error"
    UNKNOWN_DELIVERY_OUTCOME = "unknown_delivery_outcome"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    UNKNOWN_POLL_REFERENCE = "unknown_poll_reference"
    POLL_CHALLENGE_MISMATCH = "poll_challenge_mismatch"
    INVALID_OUTBOX_PAYLOAD = "invalid_outbox_payload"
    STALE_PUBLICATION = "stale_publication"


_SAFE_MESSAGES = {
    MessagingErrorCode.TEMPORARY_FAILURE: "Messaging delivery temporarily failed.",
    MessagingErrorCode.RATE_LIMITED: "Messaging delivery was rate limited.",
    MessagingErrorCode.PERMANENT_FAILURE: "Messaging delivery cannot be completed.",
    MessagingErrorCode.CONFIGURATION_ERROR: (
        "Messaging provider configuration is unavailable."
    ),
    MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME: (
        "Messaging delivery outcome is unknown."
    ),
    MessagingErrorCode.IDEMPOTENCY_CONFLICT: (
        "Idempotency key was reused for a different request."
    ),
    MessagingErrorCode.UNKNOWN_POLL_REFERENCE: (
        "Poll reference is not known to this provider instance."
    ),
    MessagingErrorCode.POLL_CHALLENGE_MISMATCH: (
        "Poll reference does not belong to this challenge."
    ),
    MessagingErrorCode.INVALID_OUTBOX_PAYLOAD: (
        "Persisted messaging event payload is invalid."
    ),
    MessagingErrorCode.STALE_PUBLICATION: (
        "Challenge publication is no longer eligible for delivery."
    ),
}


class MessagingProviderError(Exception):
    """Safe failure descriptor that never carries provider response details."""

    def __init__(
        self,
        code: MessagingErrorCode,
        *,
        retry_after_seconds: float | None = None,
    ) -> None:
        if (
            retry_after_seconds is not None
            and code is not MessagingErrorCode.RATE_LIMITED
        ):
            raise ValueError("Retry delay is valid only for rate-limited failures.")
        if retry_after_seconds is not None and (
            not isfinite(retry_after_seconds) or retry_after_seconds < 0
        ):
            raise ValueError("Retry delay must be finite and nonnegative.")
        self.code = code
        self.retryable = code in {
            MessagingErrorCode.TEMPORARY_FAILURE,
            MessagingErrorCode.RATE_LIMITED,
        }
        self.retry_after_seconds = retry_after_seconds
        super().__init__(_SAFE_MESSAGES[code])
