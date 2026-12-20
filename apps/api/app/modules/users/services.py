"""Profile resolution and role checks for authenticated API operations."""

from collections.abc import Callable, Generator
from dataclasses import dataclass

from fastapi import Depends, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.database import DatabaseConfigurationError, get_db_session
from app.modules.auth.dependencies import AuthenticatedUser, get_current_user
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.repository import get_profile_roles, get_user_profile


@dataclass(frozen=True, slots=True)
class ActiveUserProfile:
    """A verified identity with an active profile and database-backed roles."""

    profile: UserProfile
    roles: frozenset[ApplicationRole]


def resolve_active_profile(
    session: Session, user: AuthenticatedUser
) -> ActiveUserProfile:
    """Resolve profile and stored grants, rejecting invalid or inactive callers."""
    try:
        profile = get_user_profile(session, user.user_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except SQLAlchemyError:
        raise _database_unavailable() from None

    if profile is None or profile.account_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An active application profile is required.",
        )
    try:
        roles = get_profile_roles(session, profile.id)
    except SQLAlchemyError:
        raise _database_unavailable() from None
    return ActiveUserProfile(profile=profile, roles=frozenset(roles))


def get_user_session() -> Generator[Session, None, None]:
    """Map session configuration/connectivity failures to a sanitized 503."""
    try:
        yield from get_db_session()
    except (DatabaseConfigurationError, SQLAlchemyError):
        raise _database_unavailable() from None


def get_active_profile(
    user: AuthenticatedUser = Depends(get_current_user),
    session: Session = Depends(get_user_session),
) -> ActiveUserProfile:
    """FastAPI dependency for callers with an active stored profile."""
    return resolve_active_profile(session, user)


def require_roles(*required: ApplicationRole) -> Callable[..., ActiveUserProfile]:
    """Build a dependency allowing callers with any requested stored role."""
    if not required:
        raise ValueError("At least one application role is required.")

    def check_roles(
        current: ActiveUserProfile = Depends(get_active_profile),
    ) -> ActiveUserProfile:
        if current.roles.isdisjoint(required):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Required application role is missing.",
            )
        return current

    return check_roles


def update_display_name(
    session: Session, current: ActiveUserProfile, display_name: str
) -> ActiveUserProfile:
    """Persist the allowlisted display name update for the current profile."""
    current.profile.display_name = display_name
    try:
        session.commit()
        session.refresh(current.profile)
    except SQLAlchemyError:
        raise _database_unavailable() from None
    return current


def _database_unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Database is unavailable.",
    )
