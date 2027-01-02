from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.modules.automation import run_once, runtime


class _Session:
    def __init__(self, *, locked: bool = True) -> None:
        self.locked = locked

    def scalar(self, *_args, **_kwargs):
        return self.locked

    def get(self, *_args, **_kwargs):
        return None

    def add(self, *_args, **_kwargs):
        return None

    def execute(self, *_args, **_kwargs):
        return None

    def commit(self):
        return None

    def rollback(self):
        return None

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


class _LockConnection:
    def __init__(self, released=True):
        self.released = released
        self.invalidated = False
        self.closed = False

    def execute(self, *_args, **_kwargs):
        runtime.check_statement_window()
        return SimpleNamespace(scalar_one=lambda: self.released)

    def commit(self):
        return None

    def rollback(self):
        return None

    def close(self):
        self.closed = True

    def invalidate(self):
        self.invalidated = True


def test_run_pass_is_disabled_by_default():
    result = run_once.run_pass(Settings(_env_file=None), lambda: None)

    assert result.status == "disabled"
    assert result.stages == ()


def test_run_pass_uses_fixed_stage_order(monkeypatch):
    calls = []
    claims_by_kind = {
        "private_identity_start": [SimpleNamespace(update_id=uuid4())],
        "poll_answer": [SimpleNamespace(update_id=uuid4())],
        "poll_state": [SimpleNamespace(update_id=uuid4())],
    }

    monkeypatch.setattr(
        run_once,
        "publish_due_schedules",
        lambda *_args, **_kwargs: (
            calls.append("publication") or SimpleNamespace(published=1, failed=0)
        ),
    )
    monkeypatch.setattr(
        run_once, "_acquire_run_lock", lambda _sessions: _LockConnection()
    )
    monkeypatch.setattr(
        run_once,
        "claim_due_inbound_updates",
        lambda _sessions, **kwargs: (
            calls.append(f"claim:{kwargs['event_kind']}")
            or claims_by_kind[kwargs["event_kind"]]
        ),
    )
    monkeypatch.setattr(
        run_once,
        "_inbound_candidate_page",
        lambda _sessions, *, event_kind, **_kwargs: [
            claims_by_kind[event_kind][0].update_id
        ],
    )
    monkeypatch.setattr(
        run_once,
        "process_private_start_claim",
        lambda *_args: calls.append("proof") or True,
    )
    monkeypatch.setattr(
        run_once,
        "process_poll_answer_claim",
        lambda *_args: calls.append("answer") or SimpleNamespace(claim_owned=True),
    )
    monkeypatch.setattr(
        run_once,
        "process_poll_state_claim",
        lambda *_args, **_kwargs: calls.append("state") or True,
    )
    monkeypatch.setattr(
        run_once,
        "finalize_due_response_evidence",
        lambda *_args, **_kwargs: calls.append("finalization") or 2,
    )
    monkeypatch.setattr(
        run_once,
        "_settle_due_challenges",
        lambda *_args, **_kwargs: (
            calls.append("settlement") or run_once.StageResult("settlement", 0)
        ),
    )
    monkeypatch.setattr(
        run_once,
        "dispatch_telegram_outbox_events",
        lambda *_args, **kwargs: (
            calls.append("outbox")
            or SimpleNamespace(
                candidate_limit=kwargs["max_candidates_per_family"],
                attempt_limit=kwargs["max_provider_attempts"],
            ).attempt_limit
        ),
    )
    monkeypatch.setattr(
        run_once,
        "TelegramBotClient",
        lambda *_args, **_kwargs: SimpleNamespace(ensure_configured=lambda: None),
    )
    monkeypatch.setattr(
        run_once, "TelegramMessagingProvider", lambda *_args, **_kwargs: object()
    )

    result = run_once.run_pass(
        Settings(
            _env_file=None,
            automation_enabled=True,
            telegram_enabled=True,
            telegram_bot_token="123456:syntheticTokenValueForTestsOnly",
            telegram_webhook_bot_id=123,
        ),
        lambda: _Session(),
        monotonic=lambda: 1.0,
    )

    assert result.status == "completed"
    assert calls == [
        "publication",
        "claim:private_identity_start",
        "proof",
        "claim:poll_answer",
        "answer",
        "claim:poll_state",
        "state",
        "finalization",
        "settlement",
        "outbox",
    ]


def test_settlement_limits_candidates_and_successes(monkeypatch):
    ids = [uuid4() for _ in range(12)]
    advanced = []
    created = iter([True] * 10 + [True, True])

    class Session(_Session):
        def scalar(self, *_args, **_kwargs):
            return uuid4()

    monkeypatch.setattr(run_once, "_settlement_candidates", lambda _sessions: ids)
    monkeypatch.setattr(
        run_once,
        "settle_challenge",
        lambda *_args, **_kwargs: SimpleNamespace(created=next(created)),
    )
    monkeypatch.setattr(
        run_once,
        "advance_candidate_cursor",
        lambda _session, _stage, candidate: advanced.append(candidate),
    )

    result = run_once._settle_due_challenges(lambda: Session())

    assert result.processed == 10
    assert result.failed == 0
    assert advanced == ids[:10]


def test_settlement_continues_after_blocked_candidate(monkeypatch):
    ids = [uuid4(), uuid4()]
    advanced = []
    calls = []
    scalar_calls = 0

    class Session(_Session):
        def __init__(self):
            super().__init__()
            self.number = len(calls)

        def scalar(self, *_args, **_kwargs):
            nonlocal scalar_calls
            scalar_calls += 1
            return None if scalar_calls == 1 else uuid4()

    monkeypatch.setattr(run_once, "_settlement_candidates", lambda _sessions: ids)
    monkeypatch.setattr(
        run_once,
        "settle_challenge",
        lambda *_args, **_kwargs: (
            calls.append("settle") or SimpleNamespace(created=True)
        ),
    )
    monkeypatch.setattr(
        run_once,
        "advance_candidate_cursor",
        lambda _session, _stage, candidate: advanced.append(candidate),
    )

    result = run_once._settle_due_challenges(lambda: Session())

    assert result.processed == 1
    assert advanced == ids
    assert calls == ["settle"]


def test_settlement_continues_after_clean_domain_failure(monkeypatch):
    ids = [uuid4(), uuid4()]
    advanced = []
    attempted = []

    class Session(_Session):
        def scalar(self, *_args, **_kwargs):
            return uuid4()

    def settle(_session, _user, challenge_id, **_kwargs):
        attempted.append(challenge_id)
        if challenge_id == ids[0]:
            raise HTTPException(409, "settlement_not_ready")
        return SimpleNamespace(created=True)

    monkeypatch.setattr(run_once, "_settlement_candidates", lambda _sessions: ids)
    monkeypatch.setattr(run_once, "settle_challenge", settle)
    monkeypatch.setattr(
        run_once,
        "advance_candidate_cursor",
        lambda _session, _stage, candidate: advanced.append(candidate),
    )

    result = run_once._settle_due_challenges(lambda: Session())

    assert result.processed == 1
    assert result.failed == 1
    assert attempted == ids
    assert advanced == ids


@pytest.mark.parametrize(
    "failure",
    [
        OperationalError("COMMIT", {}, RuntimeError("connection lost")),
        runtime.AutomationDeadlineReached("automation_start_deadline"),
    ],
)
def test_uncertain_or_interrupted_settlement_stops_without_checkpoint(
    monkeypatch, failure
):
    challenge_id = uuid4()
    advanced = []

    class Session(_Session):
        def scalar(self, *_args, **_kwargs):
            return uuid4()

    monkeypatch.setattr(
        run_once, "_settlement_candidates", lambda _sessions: [challenge_id]
    )
    monkeypatch.setattr(
        run_once,
        "settle_challenge",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(failure),
    )
    monkeypatch.setattr(
        run_once,
        "advance_candidate_cursor",
        lambda _session, _stage, candidate: advanced.append(candidate),
    )

    with pytest.raises(type(failure)):
        run_once._settle_due_challenges(lambda: Session())

    assert advanced == []


def test_inbound_processing_keeps_rotated_order_after_database_claims(
    monkeypatch,
):
    page_order = [uuid4(), uuid4()]
    database_claim_order = list(reversed(page_order))
    processed = []
    monkeypatch.setattr(
        run_once,
        "_acquire_run_lock",
        lambda _sessions: _LockConnection(),
    )
    monkeypatch.setattr(
        run_once,
        "publish_due_schedules",
        lambda *_args, **_kwargs: SimpleNamespace(published=0, failed=0),
    )
    monkeypatch.setattr(
        run_once,
        "_inbound_candidate_page",
        lambda _sessions, *, event_kind, **_kwargs: (
            page_order if event_kind == "private_identity_start" else []
        ),
    )
    monkeypatch.setattr(
        run_once,
        "claim_due_inbound_updates",
        lambda _sessions, *, event_kind, **_kwargs: (
            [SimpleNamespace(update_id=value) for value in database_claim_order]
            if event_kind == "private_identity_start"
            else []
        ),
    )
    monkeypatch.setattr(
        run_once,
        "process_private_start_claim",
        lambda _sessions, _settings, claim: processed.append(claim.update_id) or True,
    )
    monkeypatch.setattr(
        run_once,
        "finalize_due_response_evidence",
        lambda *_args, **_kwargs: 0,
    )
    monkeypatch.setattr(
        run_once,
        "_settle_due_challenges",
        lambda *_args, **_kwargs: run_once.StageResult("settlement", 0),
    )

    result = run_once.run_pass(
        Settings(_env_file=None, automation_enabled=True, telegram_webhook_bot_id=123),
        lambda: _Session(),
        monotonic=lambda: 1.0,
    )

    assert result.status == "completed"
    assert processed == page_order


def test_duplicate_run_exits_without_starting_stages(monkeypatch):
    monkeypatch.setattr(run_once, "_acquire_run_lock", lambda _sessions: None)

    result = run_once.run_pass(
        Settings(_env_file=None, automation_enabled=True, telegram_webhook_bot_id=123),
        lambda: None,
    )

    assert result.status == "already_running"
    assert result.stages == ()


def test_invocation_window_starts_before_advisory_lock_acquisition(monkeypatch):
    observed_windows = []

    def reject_duplicate(_sessions):
        observed_windows.append(runtime._run_window.get())
        return None

    monkeypatch.setattr(run_once, "_acquire_run_lock", reject_duplicate)
    result = run_once.run_pass(
        Settings(_env_file=None, automation_enabled=True, telegram_webhook_bot_id=123),
        lambda: None,
        monotonic=lambda: 100.0,
    )

    assert result.status == "already_running"
    assert observed_windows[0].start_deadline == 145.0
    assert observed_windows[0].hard_deadline == 150.0
    assert runtime._run_window.get() is None


def test_inbound_candidate_claim_is_capped_per_kind(monkeypatch):
    observed_limits = []
    monkeypatch.setattr(
        run_once,
        "publish_due_schedules",
        lambda *_args, **_kwargs: SimpleNamespace(published=0, failed=0),
    )
    monkeypatch.setattr(
        run_once, "_acquire_run_lock", lambda _sessions: _LockConnection()
    )

    def claim(_sessions, **kwargs):
        observed_limits.append(kwargs["limit"])
        return []

    monkeypatch.setattr(run_once, "claim_due_inbound_updates", claim)
    monkeypatch.setattr(
        run_once, "_inbound_candidate_page", lambda *_args, **_kwargs: [1]
    )
    monkeypatch.setattr(
        run_once, "finalize_due_response_evidence", lambda *_args, **_kwargs: 0
    )
    monkeypatch.setattr(
        run_once,
        "_settle_due_challenges",
        lambda *_args, **_kwargs: run_once.StageResult("settlement", 0),
    )

    result = run_once.run_pass(
        Settings(_env_file=None, automation_enabled=True, telegram_webhook_bot_id=123),
        lambda: _Session(),
        monotonic=lambda: 1.0,
    )

    assert result.status == "completed"
    assert observed_limits == [25, 25, 25]


def test_run_pass_stops_after_stage_failure(monkeypatch):
    calls = []

    def fail_publication(*_args, **_kwargs):
        calls.append("publication")
        raise RuntimeError("safe failure")

    monkeypatch.setattr(run_once, "publish_due_schedules", fail_publication)
    monkeypatch.setattr(
        run_once, "_acquire_run_lock", lambda _sessions: _LockConnection()
    )

    result = run_once.run_pass(
        Settings(_env_file=None, automation_enabled=True, telegram_webhook_bot_id=123),
        lambda: _Session(),
        monotonic=lambda: 1.0,
    )

    assert result.status == "failed"
    assert calls == ["publication"]
    assert result.stages == ()


def test_run_pass_starts_no_stage_after_its_start_deadline(monkeypatch):
    calls = []
    readings = 0

    def monotonic():
        nonlocal readings
        readings += 1
        return 0.0 if readings == 1 else 45.0

    monkeypatch.setattr(
        run_once,
        "publish_due_schedules",
        lambda *_args, **_kwargs: calls.append("publication"),
    )
    monkeypatch.setattr(
        run_once, "_acquire_run_lock", lambda _sessions: _LockConnection()
    )

    result = run_once.run_pass(
        Settings(_env_file=None, automation_enabled=True, telegram_webhook_bot_id=123),
        lambda: _Session(),
        monotonic=monotonic,
    )

    assert result.status == "completed"
    assert calls == []


def test_database_statement_gate_stops_at_45_and_50_seconds(monkeypatch):
    token = runtime.begin_run_window(10.0)
    try:
        monkeypatch.setattr(runtime, "monotonic", lambda: 55.0)
        with pytest.raises(runtime.AutomationDeadlineReached):
            runtime.check_statement_window()

        monkeypatch.setattr(runtime, "monotonic", lambda: 60.0)
        with pytest.raises(runtime.AutomationDeadlineReached):
            runtime.check_statement_window()
    finally:
        runtime.end_run_window(token)


def test_deadline_reserve_and_known_outcome_recording(monkeypatch):
    token = runtime.begin_run_window(0.0)
    try:
        monkeypatch.setattr(runtime, "monotonic", lambda: 34.0)
        runtime.check_new_work_window(reserve_seconds=15)
        monkeypatch.setattr(runtime, "monotonic", lambda: 35.0)
        with pytest.raises(runtime.AutomationDeadlineReached):
            runtime.check_new_work_window(reserve_seconds=15)

        monkeypatch.setattr(runtime, "monotonic", lambda: 46.0)
        with runtime.recording_known_outcome():
            runtime.check_statement_window()
        monkeypatch.setattr(runtime, "monotonic", lambda: 50.0)
        with pytest.raises(runtime.AutomationDeadlineReached):
            with runtime.recording_known_outcome():
                pass
    finally:
        runtime.end_run_window(token)


def test_deadline_expiry_does_not_block_lock_cleanup(monkeypatch):
    token = runtime.begin_run_window(10.0)
    monkeypatch.setattr(runtime, "monotonic", lambda: 100.0)
    connection = _LockConnection()

    run_once._release_run_lock(connection, token)

    assert connection.closed
    assert not connection.invalidated


def test_unconfirmed_lock_release_invalidates_the_connection():
    token = runtime.begin_run_window(10.0)
    connection = _LockConnection(released=False)

    run_once._release_run_lock(connection, token)

    assert connection.invalidated
    assert connection.closed
