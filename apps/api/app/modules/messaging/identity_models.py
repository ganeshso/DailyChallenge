"""Verified provider identities and one-time link proofs."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class StudentExternalIdentity(Base):
    """Historically retained association proven by a private provider update."""

    __tablename__ = "student_external_identities"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_student_external_identities"),
        UniqueConstraint(
            "id",
            "student_id",
            "provider",
            "provider_account_id",
            name="uq_student_external_identities_composite",
        ),
        CheckConstraint(
            "length(btrim(provider)) > 0 AND length(btrim(provider_account_id)) > 0 "
            "AND provider_user_id ~ '^[1-9][0-9]{0,18}$'",
            name="ck_student_external_identities_provider_identity",
        ),
        CheckConstraint(
            "(status = 'active' AND revoked_at IS NULL AND "
            "revoked_by_user_profile_id IS NULL) OR "
            "(status = 'revoked' AND revoked_at IS NOT NULL AND "
            "revoked_by_user_profile_id IS NOT NULL)",
            name="ck_student_external_identities_lifecycle",
        ),
        Index(
            "uq_student_external_identities_active_provider_user",
            "provider",
            "provider_account_id",
            "provider_user_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index(
            "uq_student_external_identities_active_student",
            "provider",
            "provider_account_id",
            "student_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_student_external_identities_student_status", "student_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    student_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "students.id",
            name="fk_student_external_identities_student",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    provider_account_id: Mapped[str] = mapped_column(Text, nullable=False)
    provider_user_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'active'")
    )
    verified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by_user_profile_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_student_external_identities_revoked_by",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        )
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StudentIdentityLinkRequest(Base):
    """Single-use keyed proof credential, stored only as its HMAC digest."""

    __tablename__ = "student_identity_link_requests"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_student_identity_link_requests"),
        UniqueConstraint(
            "credential_digest", name="uq_student_identity_link_requests_digest"
        ),
        UniqueConstraint(
            "consumed_identity_id",
            name="uq_student_identity_link_requests_consumed_identity",
        ),
        CheckConstraint(
            "length(btrim(provider)) > 0 AND length(btrim(provider_account_id)) > 0",
            name="ck_student_identity_link_requests_provider",
        ),
        CheckConstraint(
            "status IN ('pending', 'consumed', 'revoked', 'expired', 'locked')",
            name="ck_student_identity_link_requests_status",
        ),
        CheckConstraint(
            "attempt_count BETWEEN 0 AND 5",
            name="ck_student_identity_link_requests_attempt_count",
        ),
        CheckConstraint(
            "expires_at > created_at", name="ck_student_identity_link_requests_expiry"
        ),
        CheckConstraint(
            "(status = 'consumed' AND consumed_identity_id IS NOT NULL AND "
            "consumed_at IS NOT NULL AND revoked_at IS NULL AND "
            "revoked_by_user_profile_id IS NULL) OR "
            "(status = 'revoked' AND consumed_identity_id IS NULL AND "
            "consumed_at IS NULL AND revoked_at IS NOT NULL AND "
            "revoked_by_user_profile_id IS NOT NULL) OR "
            "(status IN ('pending', 'expired', 'locked') AND "
            "consumed_identity_id IS NULL AND consumed_at IS NULL AND "
            "revoked_at IS NULL AND revoked_by_user_profile_id IS NULL)",
            name="ck_student_identity_link_requests_lifecycle",
        ),
        UniqueConstraint(
            "id",
            "student_id",
            "provider",
            "provider_account_id",
            name="uq_student_identity_link_requests_composite",
        ),
        ForeignKeyConstraint(
            ["consumed_identity_id", "student_id", "provider", "provider_account_id"],
            [
                "student_external_identities.id",
                "student_external_identities.student_id",
                "student_external_identities.provider",
                "student_external_identities.provider_account_id",
            ],
            name="fk_student_identity_link_requests_consumed_identity_scope",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        Index(
            "uq_student_identity_link_requests_pending_student",
            "provider",
            "provider_account_id",
            "student_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_student_identity_link_requests_expiry", "status", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    student_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "students.id",
            name="fk_student_identity_link_requests_student",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    provider_account_id: Mapped[str] = mapped_column(Text, nullable=False)
    credential_digest: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    credential_key_version: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    issued_by_user_profile_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_student_identity_link_requests_issued_by",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        ),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    consumed_identity_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by_user_profile_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_student_identity_link_requests_revoked_by",
            ondelete="RESTRICT",
            onupdate="RESTRICT",
        )
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
