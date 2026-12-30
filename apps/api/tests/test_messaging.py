"""Provider-neutral messaging contract and fake provider tests."""

import asyncio
import math
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.modules.messaging.contracts import (
    ClosePollRequest,
    GroupMessageRequest,
    PollOption,
    PrivateMessageRequest,
    PublishPollRequest,
)
from app.modules.messaging.errors import MessagingErrorCode, MessagingProviderError
from app.modules.messaging.finalization_service import (
    _private_incorrect_explanation_is_due,
)
from app.modules.messaging.lifecycle_service import _normalize_published_explanation
from app.modules.messaging.provider import MessagingProvider
from app.modules.messaging.providers.fake import (
    FakeCallOutcome,
    FakeMessagingProvider,
    FakeOperation,
)

CHALLENGE_ID = UUID("11111111-1111-4111-8111-111111111111")
GROUP_ID = UUID("22222222-2222-4222-8222-222222222222")
QUESTION_ID = UUID("33333333-3333-4333-8333-333333333333")
OPTION_A = UUID("44444444-4444-4444-8444-444444444444")
OPTION_B = UUID("55555555-5555-4555-8555-555555555555")
STUDENT_ID = UUID("66666666-6666-4666-8666-666666666666")


@pytest.mark.parametrize(
    ("elapsed", "expected"),
    (
        (timedelta(minutes=59, seconds=59), False),
        (timedelta(minutes=60), True),
        (timedelta(minutes=60, seconds=1), True),
    ),
)
def test_private_explanation_delay_boundary(elapsed: timedelta, expected: bool) -> None:
    first_receipt = datetime(2026, 12, 30, tzinfo=UTC)
    assert (
        _private_incorrect_explanation_is_due(
            first_valid_received_at=first_receipt,
            delay_minutes=60,
            finalized_answered_count=1,
            eligible_participant_count=2,
            now=first_receipt + elapsed,
        )
        is expected
    )


def test_private_explanation_accelerates_only_at_actual_full_participation() -> None:
    now = datetime(2026, 12, 30, tzinfo=UTC)
    first_receipt = now - timedelta(minutes=10)
    assert not _private_incorrect_explanation_is_due(
        first_valid_received_at=first_receipt,
        delay_minutes=60,
        finalized_answered_count=1,
        eligible_participant_count=2,
        now=now,
    )
    assert _private_incorrect_explanation_is_due(
        first_valid_received_at=first_receipt,
        delay_minutes=60,
        finalized_answered_count=2,
        eligible_participant_count=2,
        now=now,
    )


@pytest.mark.parametrize(
    "value,expected",
    (
        (None, None),
        (" \t\n\r\v\f ", None),
        ("A valid explanation.\n", "A valid explanation."),
        ("Invalid\x01text", None),
        ("x" * 4097, None),
    ),
)
def test_published_explanation_normalization_handles_invalid_content(
    value: str | None, expected: str | None
) -> None:
    assert _normalize_published_explanation(value) == expected


def poll_request(**changes: object) -> PublishPollRequest:
    values: dict[str, object] = {
        "challenge_id": CHALLENGE_ID,
        "learning_group_id": GROUP_ID,
        "question_id": QUESTION_ID,
        "question_text": "What is 2 + 2?",
        "options": (
            {"option_id": OPTION_B, "text": "Four", "display_order": 2},
            {"option_id": OPTION_A, "text": "Three", "display_order": 1},
        ),
        "idempotency_key": "challenge-111-poll",
    }
    values.update(changes)
    return PublishPollRequest.model_validate(values)


def run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


def test_poll_contract_sorts_options_and_rejects_answer_keys() -> None:
    request = poll_request()
    assert [option.option_id for option in request.options] == [OPTION_A, OPTION_B]
    assert "explanation" not in request.model_dump()
    with pytest.raises(ValidationError):
        PublishPollRequest.model_validate(
            {**request.model_dump(), "explanation": "secret"}
        )
    with pytest.raises(ValidationError):
        PollOption.model_validate(
            {
                "option_id": OPTION_A,
                "text": "Three",
                "display_order": 1,
                "is_correct": True,
            }
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"question_text": "  "},
        {"idempotency_key": " "},
        {"options": ({"option_id": OPTION_A, "text": " ", "display_order": 1},)},
        {
            "options": (
                {"option_id": OPTION_A, "text": "A", "display_order": 1},
                {"option_id": OPTION_A, "text": "B", "display_order": 2},
            )
        },
        {
            "options": (
                {"option_id": OPTION_A, "text": "A", "display_order": 1},
                {"option_id": OPTION_B, "text": "B", "display_order": 1},
            )
        },
        {
            "options": (
                {
                    "option_id": OPTION_A,
                    "text": "A",
                    "display_order": 1,
                    "correct_answer": True,
                },
                {"option_id": OPTION_B, "text": "B", "display_order": 2},
            )
        },
    ],
)
def test_invalid_poll_requests_are_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        poll_request(**changes)


def test_provider_protocol_and_all_four_operations() -> None:
    provider = FakeMessagingProvider()
    assert isinstance(provider, MessagingProvider)
    poll = run(provider.publish_poll(poll_request()))
    group = run(
        provider.send_group_message(
            GroupMessageRequest(
                challenge_id=CHALLENGE_ID,
                learning_group_id=GROUP_ID,
                text="Challenge is open",
                idempotency_key="group-open-111",
            )
        )
    )
    private = run(
        provider.send_private_message(
            PrivateMessageRequest(
                challenge_id=CHALLENGE_ID,
                student_id=STUDENT_ID,
                text="Your result is ready",
                idempotency_key="student-result-111",
            )
        )
    )
    closed = run(
        provider.close_poll(
            ClosePollRequest(
                challenge_id=CHALLENGE_ID,
                poll_reference=poll.poll_reference,
                idempotency_key="close-111",
            )
        )
    )
    assert group.message_reference.startswith("fake_send_group_message_")
    assert private.message_reference.startswith("fake_send_private_message_")
    assert closed.closed is True
    assert {call.operation for call in provider.calls} == set(FakeOperation)


def test_deterministic_references_and_instance_isolation() -> None:
    first = FakeMessagingProvider()
    second = FakeMessagingProvider()
    reference = run(first.publish_poll(poll_request())).poll_reference
    assert run(second.publish_poll(poll_request())).poll_reference == reference
    assert len(first.calls) == len(second.calls) == 1
    with pytest.raises(MessagingProviderError) as error:
        run(
            second.close_poll(
                ClosePollRequest(
                    challenge_id=CHALLENGE_ID,
                    poll_reference="missing-provider-ref",
                    idempotency_key="close-missing",
                )
            )
        )
    assert error.value.code is MessagingErrorCode.UNKNOWN_POLL_REFERENCE


def test_idempotency_deduplicates_equivalent_and_rejects_conflicting_payload() -> None:
    provider = FakeMessagingProvider()
    original = poll_request()
    first = run(provider.publish_poll(original))
    repeated = run(provider.publish_poll(original))
    assert repeated.poll_reference == first.poll_reference
    assert repeated.deduplicated is True
    assert len(provider._polls) == 1
    with pytest.raises(MessagingProviderError) as error:
        run(provider.publish_poll(poll_request(question_text="Different question")))
    assert error.value.code is MessagingErrorCode.IDEMPOTENCY_CONFLICT
    assert provider.calls[-1].outcome is FakeCallOutcome.FAILED


def test_repeated_close_is_idempotent() -> None:
    provider = FakeMessagingProvider()
    poll = run(provider.publish_poll(poll_request()))
    request = ClosePollRequest(
        challenge_id=CHALLENGE_ID,
        poll_reference=poll.poll_reference,
        idempotency_key="close-idempotent",
    )
    run(provider.close_poll(request))
    repeated = run(provider.close_poll(request))
    assert repeated.closed is True and repeated.deduplicated is True


def test_poll_cannot_be_closed_by_another_challenge() -> None:
    provider = FakeMessagingProvider()
    poll = run(provider.publish_poll(poll_request()))
    wrong_challenge = UUID("77777777-7777-4777-8777-777777777777")
    wrong_request = ClosePollRequest(
        challenge_id=wrong_challenge,
        poll_reference=poll.poll_reference,
        idempotency_key="foreign-challenge-close",
    )

    with pytest.raises(MessagingProviderError) as error:
        run(provider.close_poll(wrong_request))

    assert error.value.code is MessagingErrorCode.POLL_CHALLENGE_MISMATCH
    assert "does not belong" in str(error.value)
    assert provider._polls[poll.poll_reference] == (CHALLENGE_ID, False)
    assert "foreign-challenge-close" not in provider._deliveries
    assert provider.calls[-1].outcome is FakeCallOutcome.FAILED

    valid_close = ClosePollRequest(
        challenge_id=CHALLENGE_ID,
        poll_reference=poll.poll_reference,
        idempotency_key="valid-challenge-close",
    )
    result = run(provider.close_poll(valid_close))
    assert result.closed is True
    assert provider._polls[poll.poll_reference] == (CHALLENGE_ID, True)


def test_ambiguous_poll_publication_records_challenge_and_deduplicates_retry() -> None:
    provider = FakeMessagingProvider()
    request = poll_request(idempotency_key="ambiguous-poll-publication")
    provider.fail_next(
        FakeOperation.PUBLISH_POLL, MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
    )

    with pytest.raises(MessagingProviderError) as error:
        run(provider.publish_poll(request))

    assert error.value.code is MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
    assert error.value.retryable is False
    uncertain_reference = provider.calls[-1].result.poll_reference
    assert provider._polls[uncertain_reference] == (CHALLENGE_ID, False)
    repeated = run(provider.publish_poll(request))
    assert repeated.poll_reference == uncertain_reference
    assert repeated.deduplicated is True
    assert provider._polls[uncertain_reference] == (CHALLENGE_ID, False)


@pytest.mark.parametrize(
    ("code", "retryable", "delay"),
    [
        (MessagingErrorCode.TEMPORARY_FAILURE, True, None),
        (MessagingErrorCode.RATE_LIMITED, True, 2.5),
        (MessagingErrorCode.PERMANENT_FAILURE, False, None),
        (MessagingErrorCode.CONFIGURATION_ERROR, False, None),
    ],
)
def test_controlled_failure_then_retry(
    code: MessagingErrorCode, retryable: bool, delay: float | None
) -> None:
    provider = FakeMessagingProvider()
    provider.fail_next(
        FakeOperation.SEND_GROUP_MESSAGE, code, retry_after_seconds=delay
    )
    request = GroupMessageRequest(
        challenge_id=CHALLENGE_ID,
        learning_group_id=GROUP_ID,
        text="Hello",
        idempotency_key="group-failure-test",
    )
    with pytest.raises(MessagingProviderError) as error:
        run(provider.send_group_message(request))
    assert error.value.code is code
    assert error.value.retryable is retryable
    assert error.value.retry_after_seconds == delay
    assert provider.calls[-1].outcome is FakeCallOutcome.FAILED
    result = run(provider.send_group_message(request))
    assert result.message_reference
    assert provider.calls[-1].outcome is FakeCallOutcome.ACCEPTED


def test_unknown_outcome_is_ambiguous_but_same_key_retry_deduplicates() -> None:
    provider = FakeMessagingProvider()
    request = PrivateMessageRequest(
        challenge_id=CHALLENGE_ID,
        student_id=STUDENT_ID,
        text="Your answer was recorded",
        idempotency_key="private-unknown-outcome",
    )
    provider.fail_next(
        FakeOperation.SEND_PRIVATE_MESSAGE, MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
    )
    with pytest.raises(MessagingProviderError) as error:
        run(provider.send_private_message(request))
    assert error.value.retryable is False
    assert error.value.code is MessagingErrorCode.UNKNOWN_DELIVERY_OUTCOME
    repeated = run(provider.send_private_message(request))
    assert repeated.deduplicated is True
    assert [call.outcome for call in provider.calls] == [
        FakeCallOutcome.UNKNOWN,
        FakeCallOutcome.DEDUPLICATED,
    ]


def test_provider_errors_are_sanitized_and_retry_delay_is_rate_limit_only() -> None:
    error = MessagingProviderError(
        MessagingErrorCode.RATE_LIMITED, retry_after_seconds=3
    )
    assert "token" not in str(error).lower()
    assert "student" not in str(error).lower()
    assert error.retryable is True
    with pytest.raises(ValueError):
        MessagingProviderError(
            MessagingErrorCode.TEMPORARY_FAILURE, retry_after_seconds=1
        )


@pytest.mark.parametrize("delay", [math.nan, math.inf, -math.inf, -0.01])
def test_rate_limit_retry_delay_rejects_nonfinite_or_negative(delay: float) -> None:
    with pytest.raises(ValueError):
        MessagingProviderError(
            MessagingErrorCode.RATE_LIMITED, retry_after_seconds=delay
        )


@pytest.mark.parametrize("delay", [0.0, 2.5])
def test_rate_limit_retry_delay_accepts_finite_nonnegative_values(delay: float) -> None:
    error = MessagingProviderError(
        MessagingErrorCode.RATE_LIMITED, retry_after_seconds=delay
    )
    assert error.retry_after_seconds == delay
