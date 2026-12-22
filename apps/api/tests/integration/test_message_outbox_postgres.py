"""Guarded PostgreSQL checks for the DC-57 outbox schema and security."""

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

pytestmark = pytest.mark.integration


def test_message_outbox_is_rls_protected_and_has_named_constraints(
    integration_session: Session,
) -> None:
    protected = integration_session.execute(
        text(
            "SELECT relrowsecurity FROM pg_class "
            "WHERE oid='public.message_outbox'::regclass"
        )
    ).scalar_one()
    assert protected is True

    browser_grants = integration_session.execute(
        text(
            "SELECT has_table_privilege('anon','public.message_outbox','SELECT'), "
            "has_table_privilege('anon','public.message_outbox','INSERT'), "
            "has_table_privilege('authenticated','public.message_outbox','SELECT'), "
            "has_table_privilege('authenticated','public.message_outbox','INSERT')"
        )
    ).one()
    assert tuple(browser_grants) == (False, False, False, False)

    constraints = set(
        integration_session.scalars(
            text(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid='public.message_outbox'::regclass"
            )
        ).all()
    )
    assert constraints >= {
        "pk_message_outbox",
        "fk_message_outbox_challenge",
        "uq_message_outbox_idempotency_key",
        "uq_message_outbox_challenge_event",
        "ck_message_outbox_event_type",
        "ck_message_outbox_delivery_status",
        "ck_message_outbox_attempt_count",
        "ck_message_outbox_payload_object",
        "ck_message_outbox_timestamps",
    }
