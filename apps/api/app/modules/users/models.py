"""Application-owned profile persistence."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    FetchedValue,
    ForeignKey,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.db.base import Base

# Resolve the FK without registering Supabase-owned objects for Alembic DDL.
_auth_users = Table(
    "users", MetaData(), Column("id", Uuid, primary_key=True), schema="auth"
)


class UserProfile(Base):
    __tablename__ = "user_profiles"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_user_profiles"),
        CheckConstraint(
            "btrim(display_name) <> ''", name="ck_user_profiles_display_name"
        ),
        CheckConstraint(
            "account_status IN ('active', 'suspended', 'deactivated')",
            name="ck_user_profiles_account_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            _auth_users.c.id,
            name="fk_user_profiles_auth_users",
            ondelete="CASCADE",
            onupdate="RESTRICT",
        ),
        primary_key=True,
    )
    display_name: Mapped[str] = mapped_column(String(120))
    account_status: Mapped[str] = mapped_column(Text, server_default=text("'active'"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        server_onupdate=FetchedValue(),
    )

    @validates("display_name")
    def normalize_name(self, key: str, value: str) -> str:
        if not value.strip():
            raise ValueError("Display name is required.")
        return value.strip()


class ApplicationRole(StrEnum):
    ADMIN = "admin"
    TEACHER = "teacher"


class UserProfileRole(Base):
    __tablename__ = "user_profile_roles"
    __table_args__ = (
        PrimaryKeyConstraint("profile_id", "role", name="pk_user_profile_roles"),
    )

    profile_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "user_profiles.id",
            name="fk_user_profile_roles_profile",
            ondelete="CASCADE",
            onupdate="RESTRICT",
        ),
        primary_key=True,
    )
    role: Mapped[ApplicationRole] = mapped_column(
        Enum(
            ApplicationRole,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda roles: [r.value for r in roles],
            name="ck_user_profile_roles_role",
        ),
        primary_key=True,
    )
