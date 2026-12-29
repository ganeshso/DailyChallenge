"""Guarded PostgreSQL tests for the DC-65 durable Telegram inbox."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.messaging.inbound_repository import (
    DOWNSTREAM_NOT_IMPLEMENTED,
    SEQUENCE_BOUNDARY_AMBIGUOUS,
    SEQUENCE_BOUNDARY_UNRESOLVED,
    annotate_unhandled_claim,
    claim_due_inbound_updates,
    persist_inbound_update,
)
from app.modules.messaging.models import MessagingInboundUpdate
from app.modules.messaging.telegram_webhook import NormalizedInboundUpdate

pytestmark = pytest.mark.integration


def _settings(bot_id: int) -> Settings:
    return Settings(_env_file=None, telegram_webhook_bot_id=bot_id)


def _poll(update_id: int) -> NormalizedInboundUpdate:
    return NormalizedInboundUpdate(
        str(update_id),
        update_id,
        "poll_answer",
        {
            "poll_id": "integration-poll",
            "provider_user_id": "1234",
            "option_ids": [0],
            "option_persistent_ids": ["stable-option-0"],
        },
        b"r" * 32,
    )


def _start(update_id: int, user_id: str = "1234") -> NormalizedInboundUpdate:
    return NormalizedInboundUpdate(
        str(update_id),
        update_id,
        "private_identity_start",
        {
            "provider_user_id": user_id,
            "link_token_digest": "a" * 64,
            "credential_key_version": "v1",
        },
        user_id.encode().ljust(32, b"r")[:32],
    )


def test_inbox_security_and_transactional_deduplication(
    integration_session: Session,
) -> None:
    revision = integration_session.scalar(
        text("SELECT version_num FROM alembic_version")
    )
    assert revision == "0023_final_group_explanation_handoff"
    assert (
        integration_session.scalar(
            text(
                "SELECT relrowsecurity FROM pg_class WHERE oid="
                "'public.messaging_inbound_updates'::regclass"
            )
        )
        is True
    )
    assert (
        integration_session.scalar(
            text(
                "SELECT has_table_privilege('anon',"
                "'public.messaging_inbound_updates','SELECT')"
            )
        )
        is False
    )
    assert (
        integration_session.scalar(
            text(
                "SELECT has_table_privilege('authenticated',"
                "'public.messaging_inbound_updates','INSERT')"
            )
        )
        is False
    )

    bot_id = 9_100_000_000 + uuid4().int % 900_000_000
    settings = _settings(bot_id)
    update = _poll(100)
    first = persist_inbound_update(integration_session, settings, update)
    row = integration_session.scalar(
        select(MessagingInboundUpdate).where(
            MessagingInboundUpdate.provider_account_id == str(bot_id),
            MessagingInboundUpdate.provider_update_id == "100",
        )
    )
    assert first.accepted and not first.duplicate and row is not None
    received_at = row.received_at
    integration_session.flush()
    duplicate = persist_inbound_update(integration_session, settings, update)
    assert duplicate.accepted and duplicate.duplicate
    assert row.received_at == received_at
    assert row.status == "pending"


def test_inbox_rollback_can_be_retried(integration_session: Session) -> None:
    bot_id = 9_100_000_000 + uuid4().int % 900_000_000
    account = str(bot_id)
    settings = _settings(bot_id)
    update = _poll(101)
    persist_inbound_update(integration_session, settings, update)
    integration_session.rollback()
    assert (
        integration_session.scalar(
            select(func.count())
            .select_from(MessagingInboundUpdate)
            .where(
                MessagingInboundUpdate.provider_account_id == account,
                MessagingInboundUpdate.provider_update_id == "101",
            )
        )
        == 0
    )
    retry = persist_inbound_update(integration_session, settings, update)
    assert retry.accepted and not retry.duplicate
    integration_session.flush()


def test_concurrent_duplicate_receipts_create_one_row(
    migrated_integration_engine: Engine,
) -> None:
    bot_id = 9_100_000_000 + uuid4().int % 900_000_000
    settings = _settings(bot_id)
    update = _poll(102)
    factory = sessionmaker(bind=migrated_integration_engine, class_=Session)

    def receive() -> bool:
        with factory() as session:
            result = persist_inbound_update(session, settings, update)
            session.commit()
            return result.duplicate

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            duplicate_results = list(pool.map(lambda _item: receive(), range(2)))
        assert sorted(duplicate_results) == [False, True]
        with factory() as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(MessagingInboundUpdate)
                    .where(
                        MessagingInboundUpdate.provider_account_id == str(bot_id),
                        MessagingInboundUpdate.provider_update_id == "102",
                    )
                )
                == 1
            )
    finally:
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text(
                    "DELETE FROM messaging_inbound_updates "
                    "WHERE provider_account_id=:account"
                ),
                {"account": str(bot_id)},
            )


def test_sequence_ambiguity_is_sticky_and_link_start_preserves_marker(
    integration_session: Session,
) -> None:
    bot_id = 9_100_000_000 + uuid4().int % 900_000_000
    account = str(bot_id)
    old = MessagingInboundUpdate(
        provider="telegram",
        provider_account_id=account,
        provider_update_id="90",
        provider_sequence=90,
        sequence_epoch=0,
        event_kind="poll_answer",
        normalized_payload={},
        status="pending",
        attempt_count=0,
        received_at=integration_session.scalar(select(func.clock_timestamp()))
        - timedelta(days=8),
        available_at=integration_session.scalar(select(func.clock_timestamp()))
        - timedelta(days=8),
    )
    integration_session.add(old)
    integration_session.flush()
    settings = _settings(bot_id)
    first = persist_inbound_update(integration_session, settings, _start(103))
    assert first.accepted
    marker = integration_session.scalar(
        select(MessagingInboundUpdate).where(
            MessagingInboundUpdate.provider_account_id == account,
            MessagingInboundUpdate.provider_update_id == "103",
        )
    )
    assert marker is not None and marker.last_error_code == SEQUENCE_BOUNDARY_AMBIGUOUS
    later = persist_inbound_update(integration_session, settings, _poll(104))
    assert later.accepted
    quarantined = integration_session.scalar(
        select(MessagingInboundUpdate).where(
            MessagingInboundUpdate.provider_account_id == account,
            MessagingInboundUpdate.provider_update_id == "104",
        )
    )
    assert quarantined is not None
    assert quarantined.status == "quarantined"
    assert quarantined.last_error_code == SEQUENCE_BOUNDARY_UNRESOLVED
    assert quarantined.normalized_payload == _poll(104).normalized_payload
    later_again = persist_inbound_update(integration_session, settings, _poll(105))
    assert later_again.accepted
    assert (
        integration_session.scalar(
            select(MessagingInboundUpdate.last_error_code).where(
                MessagingInboundUpdate.provider_account_id == account,
                MessagingInboundUpdate.provider_update_id == "105",
            )
        )
        == SEQUENCE_BOUNDARY_UNRESOLVED
    )


def test_link_attempt_rate_evidence_and_claim_token_ownership(
    migrated_integration_engine: Engine,
) -> None:
    bot_id = 9_100_000_000 + uuid4().int % 900_000_000
    unrelated_bot_id = 9_100_000_000 + uuid4().int % 900_000_000
    settings = _settings(bot_id)
    unrelated_settings = _settings(unrelated_bot_id)
    factory = sessionmaker(bind=migrated_integration_engine, class_=Session)
    for update_id in range(200, 205):
        with factory() as session:
            result = persist_inbound_update(session, settings, _start(update_id))
            assert result.accepted
            session.commit()
    with factory() as session:
        result = persist_inbound_update(
            session, unrelated_settings, _start(900, user_id="900")
        )
        assert result.accepted
        session.commit()
    with factory() as session:
        limited = persist_inbound_update(session, settings, _start(205))
        assert limited.rate_limited and not limited.accepted
        stored_start = session.scalar(
            select(MessagingInboundUpdate).where(
                MessagingInboundUpdate.provider_account_id == str(bot_id),
                MessagingInboundUpdate.provider_update_id == "200",
            )
        )
        assert stored_start is not None
        assert stored_start.normalized_payload is not None
        assert stored_start.normalized_payload["provider_user_id"] == "1234"
        assert "A_123" not in repr(stored_start.normalized_payload)

    try:
        claims = claim_due_inbound_updates(
            factory,
            provider_account_id=str(bot_id),
            limit=100,
            lease_seconds=300,
        )
        assert len(claims) == 5
        with factory() as session:
            unrelated = session.scalar(
                select(MessagingInboundUpdate).where(
                    MessagingInboundUpdate.provider_account_id == str(unrelated_bot_id),
                    MessagingInboundUpdate.provider_update_id == "900",
                )
            )
            assert unrelated is not None and unrelated.status == "pending"
        stale = type(claims[0])(claims[0].update_id, uuid4())
        assert not annotate_unhandled_claim(factory, stale)
        assert annotate_unhandled_claim(factory, claims[0])
        with factory() as session:
            row = session.get(MessagingInboundUpdate, claims[0].update_id)
            assert row is not None and row.status == "processing"
            assert row.last_error_code == DOWNSTREAM_NOT_IMPLEMENTED
            assert row.processed_at is None
            row.lease_expires_at = session.scalar(
                select(func.clock_timestamp())
            ) - timedelta(seconds=1)
            session.commit()
        reclaimed = claim_due_inbound_updates(
            factory,
            provider_account_id=str(bot_id),
            limit=1,
            lease_seconds=300,
        )
        assert len(reclaimed) == 1 and reclaimed[0].update_id == claims[0].update_id
        assert reclaimed[0].claim_token != claims[0].claim_token
        assert not annotate_unhandled_claim(factory, claims[0])
        assert annotate_unhandled_claim(factory, reclaimed[0])
    finally:
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text(
                    "DELETE FROM messaging_inbound_updates "
                    "WHERE provider_account_id IN (:account, :unrelated_account)"
                ),
                {
                    "account": str(bot_id),
                    "unrelated_account": str(unrelated_bot_id),
                },
            )


def test_unhandled_claim_does_not_clear_sticky_sequence_marker(
    migrated_integration_engine: Engine,
) -> None:
    bot_id = 9_100_000_000 + uuid4().int % 900_000_000
    account = str(bot_id)
    settings = _settings(bot_id)
    factory = sessionmaker(bind=migrated_integration_engine, class_=Session)
    try:
        with factory() as session:
            now = session.scalar(select(func.clock_timestamp()))
            session.add(
                MessagingInboundUpdate(
                    provider="telegram",
                    provider_account_id=account,
                    provider_update_id="300",
                    provider_sequence=300,
                    sequence_epoch=0,
                    event_kind="poll_answer",
                    normalized_payload={},
                    status="pending",
                    attempt_count=0,
                    received_at=now - timedelta(days=8),
                    available_at=now - timedelta(days=8),
                )
            )
            session.commit()
        with factory() as session:
            persist_inbound_update(session, settings, _start(301))
            session.commit()
        claims = claim_due_inbound_updates(
            factory,
            provider_account_id=account,
            limit=100,
            lease_seconds=300,
        )
        marker_row = None
        for claim in claims:
            with factory() as session:
                row = session.get(MessagingInboundUpdate, claim.update_id)
                if row is not None and row.provider_update_id == "301":
                    marker_row = claim
                    break
        assert marker_row is not None
        assert annotate_unhandled_claim(factory, marker_row)
        with factory() as session:
            row = session.get(MessagingInboundUpdate, marker_row.update_id)
            assert row is not None
            assert row.last_error_code == SEQUENCE_BOUNDARY_AMBIGUOUS
    finally:
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text(
                    "DELETE FROM messaging_inbound_updates "
                    "WHERE provider_account_id=:account"
                ),
                {"account": account},
            )
