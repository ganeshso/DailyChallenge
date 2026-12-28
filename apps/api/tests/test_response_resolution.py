"""Unit coverage for provider-neutral response intent validation."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.modules.messaging.response_resolution import (
    ValidatedResponseIntent,
    _receipt_is_eligible,
)


def _intent(**changes) -> dict[str, object]:
    values: dict[str, object] = {
        "provider": "telegram",
        "provider_account_id": "123456789",
        "challenge_id": uuid4(),
        "question_id": uuid4(),
        "student_id": uuid4(),
        "external_identity_id": uuid4(),
        "poll_association_id": uuid4(),
        "publication_outbox_id": uuid4(),
        "inbound_update_id": uuid4(),
        "sequence_epoch": 0,
        "provider_sequence": 18,
        "received_at": datetime.now(UTC),
        "action": "answer",
        "selected_question_option_id": uuid4(),
        "selected_option_index": 1,
    }
    values.update(changes)
    return values


def test_validated_intent_accepts_answer_and_withdrawal() -> None:
    answer = ValidatedResponseIntent.model_validate(_intent())
    withdrawal = ValidatedResponseIntent.model_validate(
        _intent(
            action="withdraw",
            selected_question_option_id=None,
            selected_option_index=None,
        )
    )

    assert answer.action == "answer"
    assert withdrawal.action == "withdraw"


def test_validated_intent_rejects_missing_or_inconsistent_selection() -> None:
    with pytest.raises(ValidationError):
        ValidatedResponseIntent.model_validate(
            _intent(selected_question_option_id=None)
        )
    with pytest.raises(ValidationError):
        ValidatedResponseIntent.model_validate(
            _intent(
                action="withdraw",
                selected_question_option_id=uuid4(),
                selected_option_index=0,
            )
        )


@pytest.mark.parametrize(
    "status,closed_at,received_offset,expected",
    [
        ("published", None, timedelta(seconds=-1), True),
        ("published", None, timedelta(seconds=5), False),
        ("closed", timedelta(seconds=2), timedelta(seconds=1), True),
        ("closed", timedelta(seconds=2), timedelta(seconds=2), False),
        ("cancelled", None, timedelta(seconds=-1), False),
    ],
)
def test_receipt_cutoff_and_close_policy(
    status: str,
    closed_at: timedelta | None,
    received_offset: timedelta,
    expected: bool,
) -> None:
    now = datetime.now(UTC)
    challenge = SimpleNamespace(
        status=status,
        published_at=now - timedelta(seconds=2),
        closes_at=now + timedelta(seconds=5),
        closed_at=now + closed_at if closed_at is not None else None,
    )

    assert _receipt_is_eligible(challenge, now + received_offset) is expected
