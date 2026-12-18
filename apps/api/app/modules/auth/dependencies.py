"""FastAPI dependencies for authenticating requests."""

from dataclasses import dataclass

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.security import (
    AuthenticationConfigurationError,
    AuthenticationServiceUnavailableError,
    InvalidAccessTokenError,
    verify_supabase_access_token,
)

_BEARER_CHALLENGE = {"WWW-Authenticate": "Bearer"}
_bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """Minimal identity derived only from a successfully verified token subject."""

    user_id: str


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> AuthenticatedUser:
    """Authenticate a Bearer token and expose its verified subject as identity."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated.",
            headers=_BEARER_CHALLENGE,
        )

    try:
        settings = get_settings()
        claims = verify_supabase_access_token(credentials.credentials, settings)
    except (AuthenticationConfigurationError, ValidationError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured.",
        ) from None
    except AuthenticationServiceUnavailableError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is unavailable.",
        ) from None
    except InvalidAccessTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials.",
            headers=_BEARER_CHALLENGE,
        ) from None

    return AuthenticatedUser(user_id=claims["sub"])
