"""Guarded PostgreSQL coverage for DC-66 identity storage and service invariants."""

import hashlib
import hmac
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, event, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.messaging.identity_models import (
    StudentExternalIdentity,
    StudentIdentityLinkRequest,
)
from app.modules.messaging.identity_service import (
    process_private_start_claim,
    revoke_telegram_identity,
)
from app.modules.messaging.inbound_repository import (
    SEQUENCE_BOUNDARY_AMBIGUOUS,
    SEQUENCE_BOUNDARY_UNRESOLVED,
    InboundClaim,
    claim_due_inbound_updates,
    persist_inbound_update,
)
from app.modules.messaging.models import MessagingInboundUpdate
from app.modules.messaging.telegram_webhook import NormalizedInboundUpdate

pytestmark = pytest.mark.integration

_PEPPER = "A" * 43
_WEBHOOK_SECRET = "B" * 43
_LINK_TOKEN = "synthetic-private-link-proof"


@dataclass(frozen=True)
class _LinkScenario:
    account_id: str
    admin_id: UUID
    student_id: UUID
    request_id: UUID
    inbox_id: UUID
    identity_id: UUID | None
    claim_token: UUID


def _service_settings(bot_id: int, *, enabled: bool = True) -> Settings:
    return Settings(
        _env_file=None,
        telegram_webhook_enabled=enabled,
        telegram_webhook_bot_id=bot_id,
        telegram_webhook_secret_current=(
            SecretStr(_WEBHOOK_SECRET) if enabled else None
        ),
        telegram_bot_username="daily_challenge_test_bot" if enabled else None,
        telegram_link_token_pepper=SecretStr(_PEPPER) if enabled else None,
        telegram_link_token_pepper_version="v1",
    )


def _create_link_scenario(
    engine: Engine, *, expired: bool = False, existing_identity: bool = False
) -> tuple[_LinkScenario, Settings]:
    bot_id = 9_100_000_000 + uuid4().int % 900_000_000
    account_id = str(bot_id)
    profile_id = uuid4()
    student_id = uuid4()
    request_id = uuid4()
    inbox_id = uuid4()
    identity_id = uuid4() if existing_identity else None
    provider_user_id = "123456789"
    digest = hmac.new(
        _PEPPER.encode("ascii"), _LINK_TOKEN.encode("ascii"), hashlib.sha256
    ).digest()
    settings = _service_settings(bot_id)
    with Session(engine) as session:
        session.execute(
            text(
                "INSERT INTO auth.users "
                "(id, aud, role, email, raw_app_meta_data, raw_user_meta_data, "
                "created_at, updated_at, is_anonymous) "
                "VALUES (:id, 'authenticated', 'authenticated', :email, "
                "CAST('{}' AS jsonb), CAST('{}' AS jsonb), now(), now(), false)"
            ),
            {"id": profile_id, "email": f"dc66-{profile_id}@example.test"},
        )
        session.execute(
            text(
                "INSERT INTO user_profiles (id, display_name) "
                "VALUES (:id, 'DC66 Admin')"
            ),
            {"id": profile_id},
        )
        class_id = session.scalar(
            text("SELECT id FROM academic_classes WHERE grade_level=3 LIMIT 1")
        )
        session.execute(
            text(
                "INSERT INTO students (id, display_name, academic_class_id) "
                "VALUES (:id, 'DC66 Synthetic Student', :class_id)"
            ),
            {"id": student_id, "class_id": class_id},
        )
        if identity_id is not None:
            session.add(
                StudentExternalIdentity(
                    id=identity_id,
                    student_id=student_id,
                    provider="telegram",
                    provider_account_id=account_id,
                    provider_user_id="7654321",
                    status="active",
                    verified_at=session.scalar(select(func.clock_timestamp())),
                )
            )
        now = session.scalar(select(func.clock_timestamp()))
        created_at = now - timedelta(minutes=20 if expired else 1)
        expires_at = (
            now - timedelta(seconds=1) if expired else now + timedelta(minutes=15)
        )
        session.add(
            StudentIdentityLinkRequest(
                id=request_id,
                student_id=student_id,
                provider="telegram",
                provider_account_id=account_id,
                credential_digest=digest,
                credential_key_version="v1",
                status="pending",
                issued_by_user_profile_id=profile_id,
                created_at=created_at,
                expires_at=expires_at,
            )
        )
        session.add(
            MessagingInboundUpdate(
                id=inbox_id,
                provider="telegram",
                provider_account_id=account_id,
                provider_update_id=f"dc66-{uuid4().hex}",
                provider_sequence=0,
                sequence_epoch=0,
                event_kind="private_identity_start",
                normalized_payload={
                    "provider_user_id": provider_user_id,
                    "link_token_digest": digest.hex(),
                    "credential_key_version": "v1",
                },
                rate_limit_subject_digest=b"R" * 32,
                status="pending",
                attempt_count=0,
                received_at=now,
                available_at=now,
            )
        )
        session.commit()

    claims = claim_due_inbound_updates(
        sessionmaker(bind=engine, class_=Session),
        provider_account_id=account_id,
        limit=10,
        lease_seconds=300,
        event_kind="private_identity_start",
    )
    claim = next(item for item in claims if item.update_id == inbox_id)
    return (
        _LinkScenario(
            account_id,
            profile_id,
            student_id,
            request_id,
            inbox_id,
            identity_id,
            claim.claim_token,
        ),
        settings,
    )


def _cleanup_link_scenario(engine: Engine, scenario: _LinkScenario) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM messaging_inbound_updates WHERE id=:id"),
            {"id": scenario.inbox_id},
        )
        connection.execute(
            text("DELETE FROM student_identity_link_requests WHERE id=:id"),
            {"id": scenario.request_id},
        )
        connection.execute(
            text("DELETE FROM student_external_identities WHERE student_id=:id"),
            {"id": scenario.student_id},
        )
        connection.execute(
            text("DELETE FROM students WHERE id=:id"), {"id": scenario.student_id}
        )
        connection.execute(
            text("DELETE FROM user_profiles WHERE id=:id"), {"id": scenario.admin_id}
        )
        connection.execute(
            text("DELETE FROM auth.users WHERE id=:id"), {"id": scenario.admin_id}
        )


def _student(session: Session, class_id: UUID) -> UUID:
    return session.scalar(
        text(
            "INSERT INTO students (display_name, academic_class_id) "
            "VALUES ('Synthetic identity test', :class_id) RETURNING id"
        ),
        {"class_id": class_id},
    )


def test_identity_tables_are_private_and_reassignment_is_blocked(
    integration_session: Session, profile_identity: UUID
) -> None:
    class_id = integration_session.scalar(
        text("INSERT INTO academic_classes (grade_level) VALUES (6) RETURNING id")
    )
    first_student = _student(integration_session, class_id)
    second_student = _student(integration_session, class_id)
    identity_id = uuid4()
    account = f"dc-test-account-{uuid4().hex}"
    provider_user_id = str(8_000_000_000 + uuid4().int % 900_000_000)
    integration_session.execute(
        text(
            "INSERT INTO student_external_identities "
            "(id, student_id, provider, provider_account_id, provider_user_id, "
            "status, verified_at) VALUES (:id, :student_id, 'telegram', :account, "
            ":provider_user_id, 'active', clock_timestamp())"
        ),
        {
            "id": identity_id,
            "student_id": first_student,
            "account": account,
            "provider_user_id": provider_user_id,
        },
    )

    with pytest.raises(DBAPIError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "INSERT INTO student_external_identities "
                    "(student_id, provider, provider_account_id, provider_user_id, "
                    "status, verified_at) VALUES (:student_id, 'telegram', :account, "
                    ":provider_user_id, 'active', clock_timestamp())"
                ),
                {
                    "student_id": second_student,
                    "account": account,
                    "provider_user_id": provider_user_id,
                },
            )

    for table in ("student_external_identities", "student_identity_link_requests"):
        assert (
            integration_session.scalar(
                text(
                    "SELECT relrowsecurity FROM pg_class WHERE oid=to_regclass(:table)"
                ),
                {"table": f"public.{table}"},
            )
            is True
        )
        assert (
            integration_session.scalar(
                text("SELECT has_table_privilege('authenticated', :table, 'SELECT')"),
                {"table": f"public.{table}"},
            )
            is False
        )
        assert (
            integration_session.scalar(
                text("SELECT has_table_privilege('anon', :table, 'SELECT')"),
                {"table": f"public.{table}"},
            )
            is False
        )

    assert (
        integration_session.scalar(
            text("SELECT count(*) FROM student_external_identities WHERE id=:id"),
            {"id": identity_id},
        )
        == 1
    )

    integration_session.execute(
        text(
            "UPDATE student_external_identities SET status='revoked', "
            "revoked_at=clock_timestamp(), revoked_by_user_profile_id=:admin "
            "WHERE id=:id"
        ),
        {"admin": profile_identity, "id": identity_id},
    )
    with pytest.raises(DBAPIError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "UPDATE student_external_identities SET status='active', "
                    "revoked_at=NULL, revoked_by_user_profile_id=NULL WHERE id=:id"
                ),
                {"id": identity_id},
            )

    digest = b"D" * 32
    integration_session.execute(
        text(
            "INSERT INTO student_identity_link_requests "
            "(student_id, provider, provider_account_id, credential_digest, "
            "credential_key_version, issued_by_user_profile_id, expires_at) "
            "VALUES (:student_id, 'telegram', :account, :digest, 'test-v1', "
            ":admin, clock_timestamp() + interval '15 minutes')"
        ),
        {
            "student_id": first_student,
            "account": account,
            "digest": digest,
            "admin": profile_identity,
        },
    )
    request_id = integration_session.scalar(
        text(
            "SELECT id FROM student_identity_link_requests "
            "WHERE credential_digest=:digest"
        ),
        {"digest": digest},
    )
    integration_session.execute(
        text(
            "UPDATE student_identity_link_requests SET status='revoked', "
            "revoked_at=clock_timestamp(), revoked_by_user_profile_id=:admin "
            "WHERE id=:id"
        ),
        {"admin": profile_identity, "id": request_id},
    )
    with pytest.raises(DBAPIError):
        with integration_session.begin_nested():
            integration_session.execute(
                text(
                    "UPDATE student_identity_link_requests SET status='pending', "
                    "revoked_at=NULL, revoked_by_user_profile_id=NULL WHERE id=:id"
                ),
                {"id": request_id},
            )


def test_private_proof_consumption_finalizes_identity_and_inbox_atomically(
    migrated_integration_engine: Engine,
) -> None:
    scenario, settings = _create_link_scenario(migrated_integration_engine)
    factory = sessionmaker(bind=migrated_integration_engine, class_=Session)
    claim = InboundClaim(scenario.inbox_id, scenario.claim_token)
    try:
        assert process_private_start_claim(factory, settings, claim)
        with factory() as session:
            inbox = session.get(MessagingInboundUpdate, scenario.inbox_id)
            request = session.get(StudentIdentityLinkRequest, scenario.request_id)
            identity = session.scalar(
                select(StudentExternalIdentity).where(
                    StudentExternalIdentity.student_id == scenario.student_id
                )
            )
            assert inbox is not None and request is not None and identity is not None
            assert inbox.status == "processed"
            assert inbox.normalized_payload is None
            assert inbox.claim_token is None
            assert inbox.processed_at is not None
            assert inbox.rate_limit_subject_digest == b"R" * 32
            assert request.status == "consumed"
            assert request.consumed_identity_id == identity.id
            assert request.consumed_at is not None
            assert identity.provider_user_id == "123456789"
            assert identity.verified_at == inbox.received_at

        assert not process_private_start_claim(factory, settings, claim)
        with factory() as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(StudentExternalIdentity)
                    .where(StudentExternalIdentity.student_id == scenario.student_id)
                )
                == 1
            )
    finally:
        _cleanup_link_scenario(migrated_integration_engine, scenario)


def test_expired_private_proof_is_rejected_and_cleared(
    migrated_integration_engine: Engine,
) -> None:
    scenario, settings = _create_link_scenario(
        migrated_integration_engine, expired=True
    )
    factory = sessionmaker(bind=migrated_integration_engine, class_=Session)
    try:
        assert process_private_start_claim(
            factory, settings, InboundClaim(scenario.inbox_id, scenario.claim_token)
        )
        with factory() as session:
            inbox = session.get(MessagingInboundUpdate, scenario.inbox_id)
            request = session.get(StudentIdentityLinkRequest, scenario.request_id)
            assert inbox is not None and request is not None
            assert inbox.status == "rejected"
            assert inbox.normalized_payload is None
            assert request.status == "expired"
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(StudentExternalIdentity)
                    .where(StudentExternalIdentity.student_id == scenario.student_id)
                )
                == 0
            )
    finally:
        _cleanup_link_scenario(migrated_integration_engine, scenario)


def test_revocation_between_proof_reads_uses_fresh_locked_request_state(
    migrated_integration_engine: Engine,
) -> None:
    scenario, settings = _create_link_scenario(
        migrated_integration_engine, existing_identity=True
    )
    factory = sessionmaker(bind=migrated_integration_engine, class_=Session)
    revoke_settings = _service_settings(int(scenario.account_id), enabled=False)
    revoked_before_student_lock = False

    def revoke_before_student_lock(
        _connection, _cursor, statement, _parameters, _context, _executemany
    ) -> None:
        nonlocal revoked_before_student_lock
        if (
            not revoked_before_student_lock
            and "FROM students" in statement
            and "FOR UPDATE" in statement
        ):
            revoked_before_student_lock = True
            with factory() as admin_session:
                revoke_telegram_identity(
                    admin_session,
                    revoke_settings,
                    student_id=scenario.student_id,
                    identity_id=scenario.identity_id,
                    admin_profile_id=scenario.admin_id,
                )

    event.listen(
        migrated_integration_engine, "before_cursor_execute", revoke_before_student_lock
    )
    try:
        assert process_private_start_claim(
            factory, settings, InboundClaim(scenario.inbox_id, scenario.claim_token)
        )
        assert revoked_before_student_lock
        with factory() as session:
            request = session.get(StudentIdentityLinkRequest, scenario.request_id)
            inbox = session.get(MessagingInboundUpdate, scenario.inbox_id)
            existing_identity = session.get(
                StudentExternalIdentity, scenario.identity_id
            )
            assert request is not None and inbox is not None
            assert existing_identity is not None
            assert request.status == "revoked"
            assert existing_identity.status == "revoked"
            assert inbox.status == "rejected"
            assert inbox.normalized_payload is None
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(StudentExternalIdentity)
                    .where(
                        StudentExternalIdentity.student_id == scenario.student_id,
                        StudentExternalIdentity.status == "active",
                    )
                )
                == 0
            )
    finally:
        event.remove(
            migrated_integration_engine,
            "before_cursor_execute",
            revoke_before_student_lock,
        )
        _cleanup_link_scenario(migrated_integration_engine, scenario)


def test_processed_private_start_keeps_sticky_sequence_ambiguity(
    migrated_integration_engine: Engine,
) -> None:
    bot_id = 9_100_000_000 + uuid4().int % 900_000_000
    account_id = str(bot_id)
    settings = _service_settings(bot_id)
    factory = sessionmaker(bind=migrated_integration_engine, class_=Session)
    old_marker_id = uuid4()
    with factory() as session:
        now = session.scalar(select(func.clock_timestamp()))
        session.add(
            MessagingInboundUpdate(
                id=old_marker_id,
                provider="telegram",
                provider_account_id=account_id,
                provider_update_id=f"old-{uuid4().hex}",
                provider_sequence=1,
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
    start_update = NormalizedInboundUpdate(
        provider_update_id="dc66-marker-start",
        provider_sequence=2,
        event_kind="private_identity_start",
        normalized_payload={
            "provider_user_id": "123456789",
            "link_token_digest": "f" * 64,
            "credential_key_version": "v1",
        },
        rate_limit_subject_digest=b"R" * 32,
    )
    with factory() as session:
        assert persist_inbound_update(session, settings, start_update).accepted
        session.commit()
    claims = claim_due_inbound_updates(
        factory,
        provider_account_id=account_id,
        limit=10,
        lease_seconds=300,
        event_kind="private_identity_start",
    )
    claim = next(item for item in claims if item.update_id != old_marker_id)
    try:
        assert process_private_start_claim(factory, settings, claim)
        with factory() as session:
            private_row = session.get(MessagingInboundUpdate, claim.update_id)
            assert private_row is not None
            assert private_row.status == "rejected"
            assert private_row.normalized_payload is None
            assert private_row.last_error_code == SEQUENCE_BOUNDARY_AMBIGUOUS
            later_poll = NormalizedInboundUpdate(
                provider_update_id="dc66-marker-poll",
                provider_sequence=3,
                event_kind="poll_answer",
                normalized_payload={
                    "poll_id": "synthetic-poll",
                    "provider_user_id": "123456789",
                    "option_ids": [0],
                    "option_persistent_ids": ["synthetic-option"],
                },
                rate_limit_subject_digest=b"R" * 32,
            )
            assert persist_inbound_update(session, settings, later_poll).accepted
            session.commit()
        with factory() as session:
            quarantined = session.scalar(
                select(MessagingInboundUpdate).where(
                    MessagingInboundUpdate.provider_account_id == account_id,
                    MessagingInboundUpdate.provider_update_id == "dc66-marker-poll",
                )
            )
            assert quarantined is not None
            assert quarantined.status == "quarantined"
            assert quarantined.last_error_code == SEQUENCE_BOUNDARY_UNRESOLVED
            assert quarantined.normalized_payload == later_poll.normalized_payload
    finally:
        with migrated_integration_engine.begin() as connection:
            connection.execute(
                text(
                    "DELETE FROM messaging_inbound_updates "
                    "WHERE provider_account_id=:account"
                ),
                {"account": account_id},
            )
