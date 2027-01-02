"""Invocation-local wall-clock guards for bounded automation database work."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from time import monotonic


class AutomationDeadlineReached(RuntimeError):
    """Raised before an automation statement would start outside its time window."""


@dataclass(frozen=True, slots=True)
class RunWindow:
    """No-new-operation and hard completion instants for one invocation."""

    start_deadline: float
    hard_deadline: float


_run_window: ContextVar[RunWindow | None] = ContextVar(
    "daily_challenge_automation_run_window", default=None
)
_recording_known_outcome: ContextVar[bool] = ContextVar(
    "daily_challenge_recording_known_outcome", default=False
)


def begin_run_window(started: float) -> Token:
    """Install the pass-wide start and hard deadlines in the current context."""
    return _run_window.set(RunWindow(started + 45, started + 50))


def end_run_window(token: Token) -> None:
    """Restore the prior context after releasing the run lock."""
    _run_window.reset(token)


def check_statement_window() -> None:
    """Reject new work after 45 seconds, but allow known outcomes through 50."""
    window = _run_window.get()
    if window is None:
        return
    now = monotonic()
    if now >= window.hard_deadline:
        raise AutomationDeadlineReached("automation_hard_deadline")
    if now >= window.start_deadline and not _recording_known_outcome.get():
        raise AutomationDeadlineReached("automation_start_deadline")


def check_new_work_window(*, reserve_seconds: float = 0) -> None:
    """Require time before the no-new-work cutoff and a bounded finish reserve."""
    window = _run_window.get()
    if window is None:
        return
    now = monotonic()
    if now >= window.start_deadline or now + reserve_seconds >= window.hard_deadline:
        raise AutomationDeadlineReached("automation_start_deadline")


@contextmanager
def recording_known_outcome() -> Iterator[None]:
    """Permit bounded persistence of a provider outcome until the hard deadline."""
    token = _recording_known_outcome.set(True)
    try:
        check_statement_window()
        yield
    finally:
        _recording_known_outcome.reset(token)
