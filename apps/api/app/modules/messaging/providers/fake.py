"""Deterministic instance-local fake provider for tests and future DC-57 wiring."""

import json
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from uuid import UUID

from app.modules.messaging.contracts import (
    ClosePollRequest,
    ClosePollResult,
    GroupMessageRequest,
    MessageResult,
    MessagingRequest,
    MessagingResult,
    PrivateMessageRequest,
    PublishPollRequest,
    PublishPollResult,
)
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError


class FakeOperation(StrEnum):
    PUBLISH_POLL = "publish_poll"
    CLOSE_POLL = "close_poll"
    SEND_GROUP_MESSAGE = "send_group_message"
    SEND_PRIVATE_MESSAGE = "send_private_message"


class FakeCallOutcome(StrEnum):
    ACCEPTED = "accepted"
    DEDUPLICATED = "deduplicated"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class FakeProviderCall:
    operation: FakeOperation
    request: MessagingRequest
    outcome: FakeCallOutcome
    result: MessagingResult | None = None


@dataclass(frozen=True, slots=True)
class _Failure:
    code: MessagingErrorCode
    retry_after_seconds: float | None


class FakeMessagingProvider:
    """In-memory provider; idempotency lasts only for this instance's lifetime."""

    def __init__(self) -> None:
        self.calls: list[FakeProviderCall] = []
        self._deliveries: dict[str, tuple[str, MessagingResult]] = {}
        self._polls: dict[str, tuple[UUID, bool]] = {}
        self._failures: dict[FakeOperation, list[_Failure]] = {}

    def fail_next(
        self,
        operation: FakeOperation,
        code: MessagingErrorCode,
        *,
        retry_after_seconds: float | None = None,
    ) -> None:
        """Queue one controlled failure for the next matching operation."""
        # Reuse the public validation and safe failure contract.
        MessagingProviderError(code, retry_after_seconds=retry_after_seconds)
        self._failures.setdefault(operation, []).append(
            _Failure(code, retry_after_seconds)
        )

    async def publish_poll(self, request: PublishPollRequest) -> PublishPollResult:
        return self._execute(FakeOperation.PUBLISH_POLL, request)

    async def close_poll(self, request: ClosePollRequest) -> ClosePollResult:
        poll = self._polls.get(request.poll_reference)
        if poll is None:
            error = MessagingProviderError(MessagingErrorCode.UNKNOWN_POLL_REFERENCE)
            self.calls.append(
                FakeProviderCall(
                    FakeOperation.CLOSE_POLL, request, FakeCallOutcome.FAILED
                )
            )
            raise error
        owner_challenge_id, is_closed = poll
        if owner_challenge_id != request.challenge_id:
            self.calls.append(
                FakeProviderCall(
                    FakeOperation.CLOSE_POLL, request, FakeCallOutcome.FAILED
                )
            )
            raise MessagingProviderError(MessagingErrorCode.POLL_CHALLENGE_MISMATCH)
        result = self._execute(FakeOperation.CLOSE_POLL, request)
        self._polls[request.poll_reference] = (owner_challenge_id, True)
        return result

    async def send_group_message(self, request: GroupMessageRequest) -> MessageResult:
        return self._execute(FakeOperation.SEND_GROUP_MESSAGE, request)

    async def send_private_message(
        self, request: PrivateMessageRequest
    ) -> MessageResult:
        return self._execute(FakeOperation.SEND_PRIVATE_MESSAGE, request)

    def _execute(
        self, operation: FakeOperation, request: MessagingRequest
    ) -> MessagingResult:
        fingerprint = json.dumps(
            request.model_dump(mode="json", exclude={"idempotency_key"}),
            sort_keys=True,
            separators=(",", ":"),
        )
        existing = self._deliveries.get(request.idempotency_key)
        if existing is not None:
            old_fingerprint, old_result = existing
            if old_fingerprint != f"{operation.value}:{fingerprint}":
                self.calls.append(
                    FakeProviderCall(operation, request, FakeCallOutcome.FAILED)
                )
                raise MessagingProviderError(MessagingErrorCode.IDEMPOTENCY_CONFLICT)
            result = old_result.model_copy(update={"deduplicated": True})
            self.calls.append(
                FakeProviderCall(
                    operation, request, FakeCallOutcome.DEDUPLICATED, result
                )
            )
            return result

        failure = self._next_failure(operation)
        if failure is not None:
            if failure.code is MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME:
                result = self._make_result(operation, request)
                self._deliveries[request.idempotency_key] = (
                    f"{operation.value}:{fingerprint}",
                    result,
                )
                if isinstance(result, PublishPollResult):
                    assert isinstance(request, PublishPollRequest)
                    self._polls[result.poll_reference] = (request.challenge_id, False)
                self.calls.append(
                    FakeProviderCall(
                        operation, request, FakeCallOutcome.UNKNOWN, result
                    )
                )
            else:
                self.calls.append(
                    FakeProviderCall(operation, request, FakeCallOutcome.FAILED)
                )
            raise MessagingProviderError(
                failure.code, retry_after_seconds=failure.retry_after_seconds
            )

        result = self._make_result(operation, request)
        if isinstance(result, PublishPollResult):
            assert isinstance(request, PublishPollRequest)
            self._polls[result.poll_reference] = (request.challenge_id, False)
        self._deliveries[request.idempotency_key] = (
            f"{operation.value}:{fingerprint}",
            result,
        )
        self.calls.append(
            FakeProviderCall(operation, request, FakeCallOutcome.ACCEPTED, result)
        )
        return result

    def _next_failure(self, operation: FakeOperation) -> _Failure | None:
        pending = self._failures.get(operation)
        if not pending:
            return None
        failure = pending.pop(0)
        if not pending:
            del self._failures[operation]
        return failure

    @staticmethod
    def _make_result(
        operation: FakeOperation, request: MessagingRequest
    ) -> MessagingResult:
        digest = sha256(request.idempotency_key.encode()).hexdigest()[:24]
        reference = f"fake_{operation.value}_{digest}"
        if operation is FakeOperation.PUBLISH_POLL:
            assert isinstance(request, PublishPollRequest)
            return PublishPollResult(
                poll_reference=reference,
                provider="fake",
                provider_account_id="fake-account",
                provider_poll_id=reference,
                provider_chat_id="fake-chat",
                provider_message_id=digest,
                option_id_order=tuple(option.option_id for option in request.options),
            )
        if operation is FakeOperation.CLOSE_POLL:
            assert isinstance(request, ClosePollRequest)
            return ClosePollResult(poll_reference=request.poll_reference)
        return MessageResult(message_reference=reference)
