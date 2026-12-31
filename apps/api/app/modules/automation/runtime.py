"""Invocation-local wall-clock guards for bounded automation database work."""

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


def begin_run_window(started: float) -> Token:
    """Install the pass-wide start and hard deadlines in the current context."""
    return _run_window.set(RunWindow(started + 45, started + 50))


def end_run_window(token: Token) -> None:
    """Restore the prior context after releasing the run lock."""
    _run_window.reset(token)


def check_statement_window() -> None:
    """Reject a new database operation after 45 seconds or the 50-second cap."""
    window = _run_window.get()
    if window is None:
        return
    now = monotonic()
    if now >= window.hard_deadline:
        raise AutomationDeadlineReached("automation_hard_deadline")
    if now >= window.start_deadline:
        raise AutomationDeadlineReached("automation_start_deadline")
