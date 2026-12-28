"""Admin-managed Telegram link credentials and atomic proof consumption."""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.messaging.identity_models import (
    StudentExternalIdentity,
    StudentIdentityLinkRequest,
)
from app.modules.messaging.inbound_repository import (
    PROVIDER_TELEGRAM,
    SEQUENCE_BOUNDARY_AMBIGUOUS,
    InboundClaim,
    acquire_provider_sequence_lock,
)
from app.modules.messaging.models import MessagingInboundUpdate
from app.modules.students.models import Student

LINK_TTL_MINUTES = 15
LINK_ATTEMPT_LIMIT = 5


@dataclass(frozen=True)
class IssuedTelegramLink:
    deep_link: str
    expires_at: datetime


def issue_telegram_link(
    session: Session,
    settings: Settings,
    *,
    student_id: UUID,
    admin_profile_id: UUID,
) -> IssuedTelegramLink:
    """Supersede prior proof and issue a short-lived bearer link atomically."""
    account_id, username, pepper = _issuance_configuration(settings)
    student = session.scalar(
        select(Student).where(Student.id == student_id).with_for_update()
    )
    if student is None:
        raise IdentityLinkError("student_not_found")
    if student.status != "active":
        raise IdentityLinkError("student_inactive")
    active_identity = session.scalar(
        select(StudentExternalIdentity.id).where(
            StudentExternalIdentity.student_id == student_id,
            StudentExternalIdentity.provider == PROVIDER_TELEGRAM,
            StudentExternalIdentity.provider_account_id == account_id,
            StudentExternalIdentity.status == "active",
        )
    )
    if active_identity is not None:
        raise IdentityLinkError("identity_already_linked")
    now = session.scalar(select(func.clock_timestamp()))
    pending = session.scalars(
        select(StudentIdentityLinkRequest)
        .where(
            StudentIdentityLinkRequest.student_id == student_id,
            StudentIdentityLinkRequest.provider == PROVIDER_TELEGRAM,
            StudentIdentityLinkRequest.provider_account_id == account_id,
            StudentIdentityLinkRequest.status == "pending",
        )
        .with_for_update()
    ).all()
    for old in pending:
        old.status = "revoked"
        old.revoked_at = now
        old.revoked_by_user_profile_id = admin_profile_id

    token = secrets.token_urlsafe(32)
    digest = hmac.new(pepper, token.encode("ascii"), hashlib.sha256).digest()
    expires_at = now + timedelta(minutes=LINK_TTL_MINUTES)
    request = StudentIdentityLinkRequest(
        student_id=student_id,
        provider=PROVIDER_TELEGRAM,
        provider_account_id=account_id,
        credential_digest=digest,
        credential_key_version=settings.telegram_link_token_pepper_version,
        status="pending",
        issued_by_user_profile_id=admin_profile_id,
        created_at=now,
        expires_at=expires_at,
    )
    session.add(request)
    session.commit()
    return IssuedTelegramLink(f"https://t.me/{username}?start={token}", expires_at)


def revoke_telegram_identity(
    session: Session,
    settings: Settings,
    *,
    student_id: UUID,
    identity_id: UUID,
    admin_profile_id: UUID,
) -> None:
    """Revoke an identity and outstanding proofs while holding the student lock."""
    account_id = _configured_account(settings)
    student = session.scalar(
        select(Student).where(Student.id == student_id).with_for_update()
    )
    if student is None:
        raise IdentityLinkError("identity_not_found")
    identity = session.scalar(
        select(StudentExternalIdentity)
        .where(
            StudentExternalIdentity.id == identity_id,
            StudentExternalIdentity.student_id == student_id,
            StudentExternalIdentity.provider == PROVIDER_TELEGRAM,
            StudentExternalIdentity.provider_account_id == account_id,
        )
        .with_for_update()
    )
    if identity is None:
        raise IdentityLinkError("identity_not_found")
    now = session.scalar(select(func.clock_timestamp()))
    if identity.status == "active":
        identity.status = "revoked"
        identity.revoked_at = now
        identity.revoked_by_user_profile_id = admin_profile_id
    pending = session.scalars(
        select(StudentIdentityLinkRequest)
        .where(
            StudentIdentityLinkRequest.student_id == student_id,
            StudentIdentityLinkRequest.provider == identity.provider,
            StudentIdentityLinkRequest.provider_account_id == account_id,
            StudentIdentityLinkRequest.status == "pending",
        )
        .with_for_update()
    ).all()
    for request in pending:
        request.status = "revoked"
        request.revoked_at = now
        request.revoked_by_user_profile_id = admin_profile_id
    session.commit()


class IdentityLinkError(ValueError):
    """Sanitized service outcome suitable for mapping to an API response."""


def process_private_start_claim(
    session_factory: sessionmaker[Session],
    settings: Settings,
    claim: InboundClaim,
) -> bool:
    """Consume valid private proof and finalize the inbox row in one transaction."""
    with session_factory() as session:
        claim_hint = session.execute(
            select(
                MessagingInboundUpdate.provider,
                MessagingInboundUpdate.provider_account_id,
            ).where(
                MessagingInboundUpdate.id == claim.update_id,
                MessagingInboundUpdate.status == "processing",
                MessagingInboundUpdate.claim_token == claim.claim_token,
            )
        ).one_or_none()
        if claim_hint is None:
            return False
        acquire_provider_sequence_lock(
            session,
            provider=claim_hint.provider,
            provider_account_id=claim_hint.provider_account_id,
        )
        inbox = session.scalar(
            select(MessagingInboundUpdate)
            .where(
                MessagingInboundUpdate.id == claim.update_id,
                MessagingInboundUpdate.status == "processing",
                MessagingInboundUpdate.claim_token == claim.claim_token,
            )
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        if inbox is None:
            return False
        payload = inbox.normalized_payload
        if (
            inbox.provider != PROVIDER_TELEGRAM
            or settings.telegram_webhook_bot_id is None
            or inbox.provider_account_id != str(settings.telegram_webhook_bot_id)
            or inbox.event_kind != "private_identity_start"
            or not isinstance(payload, dict)
        ):
            _finish_inbox(inbox, "rejected", "identity_event_invalid")
            session.commit()
            return True

        raw_digest = payload.get("link_token_digest")
        key_version = payload.get("credential_key_version")
        provider_user_id = payload.get("provider_user_id")
        if (
            not isinstance(raw_digest, str)
            or len(raw_digest) != 64
            or any(character not in "0123456789abcdef" for character in raw_digest)
            or not isinstance(key_version, str)
            or not isinstance(provider_user_id, str)
            or not provider_user_id.isascii()
            or not provider_user_id.isdecimal()
            or provider_user_id.startswith("0")
        ):
            _finish_inbox(inbox, "rejected", "identity_proof_invalid")
            session.commit()
            return True
        try:
            candidate = bytes.fromhex(raw_digest)
        except ValueError:
            _finish_inbox(inbox, "rejected", "identity_proof_invalid")
            session.commit()
            return True

        request = session.scalar(
            select(StudentIdentityLinkRequest).where(
                StudentIdentityLinkRequest.credential_digest == candidate
            )
        )
        if request is None:
            _finish_inbox(inbox, "rejected", "identity_proof_unknown")
            session.commit()
            return True
        if not hmac.compare_digest(candidate, request.credential_digest):
            _finish_inbox(inbox, "rejected", "identity_proof_mismatch")
            session.commit()
            return True
        student = session.scalar(
            select(Student).where(Student.id == request.student_id).with_for_update()
        )
        if student is None:
            _finish_inbox(inbox, "rejected", "identity_student_missing")
            session.commit()
            return True
        request = session.scalar(
            select(StudentIdentityLinkRequest)
            .where(StudentIdentityLinkRequest.id == request.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if request is None:
            _finish_inbox(inbox, "rejected", "identity_proof_unknown")
            session.commit()
            return True

        now = session.scalar(select(func.clock_timestamp()))
        rejection: str | None = None
        identity: StudentExternalIdentity | None = None
        if (
            key_version != settings.telegram_link_token_pepper_version
            or key_version != request.credential_key_version
        ):
            rejection = "identity_key_version_unsupported"
        elif request.status != "pending":
            rejection = "identity_request_terminal"
        elif request.provider_account_id != inbox.provider_account_id:
            rejection = "identity_account_mismatch"
        elif request.created_at > inbox.received_at:
            rejection = "identity_proof_too_early"
        elif inbox.received_at >= request.expires_at:
            request.status = "expired"
            rejection = "identity_proof_expired"
        elif request.attempt_count >= LINK_ATTEMPT_LIMIT:
            request.status = "locked"
            rejection = "identity_request_locked"
        elif student.status != "active":
            request.attempt_count += 1
            rejection = "identity_student_inactive"
        else:
            request.attempt_count += 1
            history = session.scalars(
                select(StudentExternalIdentity)
                .where(
                    StudentExternalIdentity.provider == request.provider,
                    StudentExternalIdentity.provider_account_id
                    == request.provider_account_id,
                    StudentExternalIdentity.provider_user_id == provider_user_id,
                )
                .with_for_update()
            ).all()
            if any(row.student_id != student.id for row in history):
                request.status = "locked"
                request.attempt_count = LINK_ATTEMPT_LIMIT
                rejection = "identity_already_assigned"
            elif any(row.status == "active" for row in history):
                # The already established same-student link is idempotent; retire
                # this redundant proof without creating a second active identity.
                request.status = "expired"
                rejection = "identity_already_linked"
            else:
                identity = StudentExternalIdentity(
                    student_id=student.id,
                    provider=request.provider,
                    provider_account_id=request.provider_account_id,
                    provider_user_id=provider_user_id,
                    status="active",
                    verified_at=inbox.received_at,
                )
                session.add(identity)
                session.flush()
                request.status = "consumed"
                request.consumed_identity_id = identity.id
                request.consumed_at = now

        if (
            rejection is not None
            and request.status == "pending"
            and request.attempt_count >= LINK_ATTEMPT_LIMIT
        ):
            request.status = "locked"
        _finish_inbox(
            inbox,
            "processed" if identity is not None else "rejected",
            rejection,
        )
        session.commit()
        return True


def _finish_inbox(
    inbox: MessagingInboundUpdate, status: str, error: str | None
) -> None:
    inbox.status = status
    inbox.claimed_at = None
    inbox.lease_expires_at = None
    inbox.claim_token = None
    inbox.processed_at = func.clock_timestamp()
    inbox.normalized_payload = None
    inbox.last_error_code = (
        SEQUENCE_BOUNDARY_AMBIGUOUS
        if inbox.last_error_code == SEQUENCE_BOUNDARY_AMBIGUOUS
        else error
    )


def _configured_account(settings: Settings) -> str:
    if settings.telegram_webhook_bot_id is None:
        raise IdentityLinkError("identity_configuration_missing")

    return str(settings.telegram_webhook_bot_id)


def _issuance_configuration(settings: Settings) -> tuple[str, str, bytes]:
    account_id = _configured_account(settings)
    if (
        not settings.telegram_webhook_enabled
        or settings.telegram_webhook_secret_current is None
    ):
        raise IdentityLinkError("identity_configuration_missing")
    if not settings.telegram_bot_username:
        raise IdentityLinkError("identity_configuration_missing")
    return account_id, settings.telegram_bot_username, _pepper(settings)


def _pepper(settings: Settings) -> bytes:
    if settings.telegram_link_token_pepper is None:
        raise IdentityLinkError("identity_configuration_missing")
    return settings.telegram_link_token_pepper.get_secret_value().encode("ascii")
