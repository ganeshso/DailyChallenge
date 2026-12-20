"""Profile reads using the caller's request-scoped session."""

from uuid import UUID

from sqlalchemy.orm import Session

from app.modules.auth.dependencies import AuthenticatedUser
from app.modules.users.models import UserProfile


def get_user_profile(session: Session, user: AuthenticatedUser) -> UserProfile | None:
    """Resolve get_current_user's verified subject without provisioning a profile."""
    try:
        identity = UUID(user.user_id)
    except ValueError:
        raise ValueError("Invalid Supabase subject.") from None
    if str(identity) != user.user_id.lower():
        raise ValueError("Invalid Supabase subject.")
    return session.get(UserProfile, identity)
