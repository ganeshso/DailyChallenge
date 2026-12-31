"""Guarded PostgreSQL checks for DC-87 durable fair continuation."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import Uuid, column, event, select, text, values
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.automation import run_once, runtime
from app.modules.automation.cursors import (
    advance_candidate_cursor,
    rotating_candidate_page,
)

pytestmark = pytest.mark.integration


def test_rotating_candidate_cursor_revisits_prior_page(
    integration_session: Session,
) -> None:
    """The same durable cursor continues and wraps after the last key."""
    candidate_ids = sorted((uuid4(), uuid4(), uuid4()))
    candidate_rows = values(
        column("candidate_id", Uuid(as_uuid=True)), name="dc87_candidates"
    ).data([(candidate_id,) for candidate_id in candidate_ids])
    sessions = sessionmaker(
        bind=integration_session.connection(),
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    cursor_key = f"test:{uuid4().hex}"
    statement = select(candidate_rows.c.candidate_id)

    first_page = rotating_candidate_page(
        sessions,
        stage_key=cursor_key,
        candidate_key=candidate_rows.c.candidate_id,
        statement=statement,
        limit=2,
    )
    second_page = rotating_candidate_page(
        sessions,
        stage_key=cursor_key,
        candidate_key=candidate_rows.c.candidate_id,
        statement=statement,
        limit=2,
    )

    assert first_page == candidate_ids[:2]
    assert second_page == [candidate_ids[2], candidate_ids[0]]


def test_unfinished_page_keeps_its_candidates_after_repeated_deadlines(
    integration_session: Session,
) -> None:
    """Only acknowledged work advances the keyset after an interrupted pass."""
    candidate_ids = sorted((uuid4(), uuid4(), uuid4(), uuid4()))
    candidate_rows = values(
        column("candidate_id", Uuid(as_uuid=True)), name="dc87_interrupt_candidates"
    ).data([(candidate_id,) for candidate_id in candidate_ids])
    sessions = sessionmaker(
        bind=integration_session.connection(),
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    cursor_key = f"test:interrupted:{uuid4().hex}"
    statement = select(candidate_rows.c.candidate_id)

    first_deadline_page = rotating_candidate_page(
        sessions,
        stage_key=cursor_key,
        candidate_key=candidate_rows.c.candidate_id,
        statement=statement,
        limit=2,
        advance=False,
    )
    repeated_deadline_page = rotating_candidate_page(
        sessions,
        stage_key=cursor_key,
        candidate_key=candidate_rows.c.candidate_id,
        statement=statement,
        limit=2,
        advance=False,
    )
    assert first_deadline_page == repeated_deadline_page == candidate_ids[:2]

    with sessions() as session:
        advance_candidate_cursor(session, cursor_key, candidate_ids[0])
        session.commit()
    restarted_page = rotating_candidate_page(
        sessions,
        stage_key=cursor_key,
        candidate_key=candidate_rows.c.candidate_id,
        statement=statement,
        limit=2,
        advance=False,
    )
    assert restarted_page == candidate_ids[1:3]


def test_one_processed_candidate_per_pass_rotates_through_all_candidates(
    integration_session: Session,
) -> None:
    """A bounded page does not skip candidates when each pass handles one."""
    candidate_ids = sorted(uuid4() for _ in range(10))
    candidate_rows = values(
        column("candidate_id", Uuid(as_uuid=True)), name="dc87_one_at_a_time"
    ).data([(candidate_id,) for candidate_id in candidate_ids])
    sessions = sessionmaker(
        bind=integration_session.connection(),
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    cursor_key = f"test:one-at-a-time:{uuid4().hex}"
    statement = select(candidate_rows.c.candidate_id)
    with sessions() as session:
        advance_candidate_cursor(session, cursor_key, candidate_ids[6])
        session.commit()
    processed = []

    for _ in candidate_ids:
        page = rotating_candidate_page(
            sessions,
            stage_key=cursor_key,
            candidate_key=candidate_rows.c.candidate_id,
            statement=statement,
            limit=4,
            advance=False,
        )
        candidate_id = page[0]
        processed.append(candidate_id)
        with sessions() as session:
            advance_candidate_cursor(session, cursor_key, candidate_id)
            session.commit()

    assert processed == candidate_ids[7:] + candidate_ids[:7]


def test_automation_cursor_table_has_rls_and_no_browser_grants(
    integration_session: Session,
) -> None:
    """Cursor state is not readable or writable by browser database roles."""
    protected = integration_session.scalar(
        text(
            "SELECT relrowsecurity FROM pg_class "
            "WHERE oid='public.automation_stage_cursors'::regclass"
        )
    )
    grants = integration_session.execute(
        text(
            """
            SELECT
                has_table_privilege(
                    'anon', 'public.automation_stage_cursors', 'SELECT'
                ),
                has_table_privilege(
                    'anon', 'public.automation_stage_cursors', 'INSERT'
                ),
                has_table_privilege(
                    'authenticated', 'public.automation_stage_cursors', 'SELECT'
                ),
                has_table_privilege(
                    'authenticated', 'public.automation_stage_cursors', 'INSERT'
                )
            """
        )
    ).one()

    assert protected is True
    assert tuple(grants) == (False, False, False, False)


def test_concurrent_runner_invocation_is_a_database_noop(
    migrated_integration_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second process that overlaps the first cannot start lifecycle stages."""
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    entered_publication = Event()
    release_publication = Event()

    def publication(*_args, **_kwargs):
        entered_publication.set()
        assert release_publication.wait(timeout=10)
        return SimpleNamespace(published=0, failed=0)

    monkeypatch.setattr(run_once, "publish_due_schedules", publication)
    monkeypatch.setattr(
        run_once, "_inbound_candidate_page", lambda *_args, **_kwargs: []
    )
    monkeypatch.setattr(
        run_once, "claim_due_inbound_updates", lambda *_args, **_kwargs: []
    )
    monkeypatch.setattr(
        run_once, "finalize_due_response_evidence", lambda *_args, **_kwargs: 0
    )
    settings = Settings(
        _env_file=None, automation_enabled=True, telegram_webhook_bot_id=123
    )

    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(run_once.run_pass, settings, sessions)
        assert entered_publication.wait(timeout=5)
        second = run_once.run_pass(settings, sessions)
        release_publication.set()
        first_result = first.result(timeout=10)

    assert second.status == "already_running"
    assert first_result.status == "completed"


def test_deadline_expiry_releases_lock_for_the_next_invocation(
    migrated_integration_engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A blocked stage expires, cleans up its lock, and the next pass proceeds."""
    sessions = sessionmaker(migrated_integration_engine, expire_on_commit=False)
    settings = Settings(
        _env_file=None, automation_enabled=True, telegram_webhook_bot_id=123
    )
    started = monotonic()
    expire_pass = [False]

    def runtime_clock():
        return started + 50 if expire_pass[0] else monotonic()

    monkeypatch.setattr(runtime, "monotonic", runtime_clock)

    def enforce_deadline(*_args, **_kwargs):
        runtime.check_statement_window()

    event.listen(migrated_integration_engine, "before_cursor_execute", enforce_deadline)

    def expired_publication(*_args, **_kwargs):
        expire_pass[0] = True
        with sessions() as session:
            session.execute(text("SELECT 1"))
        return SimpleNamespace(published=0, failed=0)

    monkeypatch.setattr(run_once, "publish_due_schedules", expired_publication)
    try:
        first = run_once.run_pass(settings, sessions, monotonic=lambda: started)
        assert first.status == "deadline"

        monkeypatch.setattr(runtime, "monotonic", monotonic)
        monkeypatch.setattr(
            run_once,
            "publish_due_schedules",
            lambda *_args, **_kwargs: SimpleNamespace(published=0, failed=0),
        )
        monkeypatch.setattr(
            run_once, "_inbound_candidate_page", lambda *_args, **_kwargs: []
        )
        monkeypatch.setattr(
            run_once, "claim_due_inbound_updates", lambda *_args, **_kwargs: []
        )
        monkeypatch.setattr(
            run_once, "finalize_due_response_evidence", lambda *_args, **_kwargs: 0
        )
        second = run_once.run_pass(settings, sessions)

        assert second.status == "completed"
    finally:
        event.remove(
            migrated_integration_engine, "before_cursor_execute", enforce_deadline
        )
