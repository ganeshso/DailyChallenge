"""Profile reads using the caller's request-scoped session."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.users.models import ApplicationRole, UserProfile, UserProfileRole


def get_user_profile(session: Session, user_id: str) -> UserProfile | None:
    """Resolve a verified subject without provisioning a profile."""
    try:
        identity = UUID(user_id)
    except ValueError:
        raise ValueError("Invalid Supabase subject.") from None
    if str(identity) != user_id.lower():
        raise ValueError("Invalid Supabase subject.")
    return session.get(UserProfile, identity)


def get_profile_roles(session: Session, profile_id: UUID) -> set[ApplicationRole]:
    """Return only roles explicitly stored for an application profile."""
    return set(
        session.scalars(
            select(UserProfileRole.role).where(UserProfileRole.profile_id == profile_id)
        ).all()
    )
