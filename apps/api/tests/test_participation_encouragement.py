from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.modules.messaging.finalization_service import (
    _participation_encouragement_is_due,
)


def _challenge(**changes: object) -> SimpleNamespace:
    now = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
    values: dict[str, object] = {
        "lifecycle_policy_version": "participation-v1",
        "status": "published",
        "closed_at": None,
        "published_at": now,
        "closes_at": now + timedelta(hours=4),
        "participation_evaluation_delay_minutes": 60,
        "participation_required_count": 3,
        "early_completion_required_count": 5,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def test_encouragement_evaluation_delay_is_inclusive_and_uses_frozen_override() -> None:
    challenge = _challenge(participation_evaluation_delay_minutes=30)
    due_at = challenge.published_at + timedelta(minutes=30)
    assert not _participation_encouragement_is_due(
        challenge, finalized_answered_count=3, now=due_at - timedelta(microseconds=1)
    )
    assert _participation_encouragement_is_due(
        challenge, finalized_answered_count=3, now=due_at
    )
    assert _participation_encouragement_is_due(
        challenge, finalized_answered_count=3, now=due_at + timedelta(microseconds=1)
    )


def test_encouragement_threshold_is_inclusive_and_early_completion_suppresses() -> None:
    challenge = _challenge(
        participation_threshold_percent=75,
        participation_required_count=3,
        early_completion_required_count=4,
    )
    due_at = challenge.published_at + timedelta(minutes=60)
    assert not _participation_encouragement_is_due(
        challenge, finalized_answered_count=2, now=due_at
    )
    assert _participation_encouragement_is_due(
        challenge, finalized_answered_count=3, now=due_at
    )
    assert not _participation_encouragement_is_due(
        challenge, finalized_answered_count=4, now=due_at
    )


def test_encouragement_requires_open_challenge_before_effective_close() -> None:
    due_at = datetime(2026, 12, 29, 13, 0, tzinfo=UTC)
    assert not _participation_encouragement_is_due(
        _challenge(status="closed", closed_at=due_at),
        finalized_answered_count=3,
        now=due_at,
    )
    assert not _participation_encouragement_is_due(
        _challenge(closes_at=due_at), finalized_answered_count=3, now=due_at
    )
