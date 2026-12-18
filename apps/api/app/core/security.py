"""Supabase JWT verification and reusable FastAPI identity dependency."""

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient
from jwt.exceptions import (
    PyJWKClientConnectionError,
    PyJWKClientError,
    PyJWKSetError,
    PyJWTError,
)
from pydantic import ValidationError

from app.core.config import Settings, get_settings

_JWKS_CACHE_LIFESPAN_SECONDS = 300
_JWKS_REQUEST_TIMEOUT_SECONDS = 5
_JWKS_REFRESH_COOLDOWN_SECONDS = 30
_BEARER_CHALLENGE = {"WWW-Authenticate": "Bearer"}


class AuthenticationConfigurationError(Exception):
    """Raised when required Supabase verification settings are unavailable."""


class InvalidAccessTokenError(Exception):
    """Raised when a token is malformed or fails any verification check."""


class AuthenticationServiceUnavailableError(Exception):
    """Raised when Supabase JWKS cannot be retrieved or parsed."""


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """Minimal identity derived only from a successfully verified token subject."""

    user_id: str


@lru_cache(maxsize=16)
def _get_jwks_client(jwks_url: str) -> PyJWKClient:
    """Reuse PyJWT's cached JWKS client and its unknown-kid refresh behavior."""
    return PyJWKClient(
        jwks_url,
        cache_jwk_set=True,
        lifespan=_JWKS_CACHE_LIFESPAN_SECONDS,
        timeout=_JWKS_REQUEST_TIMEOUT_SECONDS,
        cooldown_duration=_JWKS_REFRESH_COOLDOWN_SECONDS,
    )


def verify_supabase_access_token(
    token: str,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Verify ES256 signature and required Supabase claims, returning claims only."""
    try:
        configured_settings = settings or get_settings()
    except ValidationError:
        raise AuthenticationConfigurationError(
            "Supabase JWT verification configuration is invalid."
        ) from None
    issuer = configured_settings.supabase_issuer
    jwks_url = configured_settings.supabase_jwks_url
    if issuer is None or jwks_url is None:
        raise AuthenticationConfigurationError(
            "Supabase JWT verification is not configured."
        )

    try:
        header = jwt.get_unverified_header(token)
    except (PyJWTError, TypeError):
        raise InvalidAccessTokenError("Invalid access token.") from None

    if (
        header.get("alg") != "ES256"
        or not isinstance(header.get("kid"), str)
        or not header["kid"]
    ):
        raise InvalidAccessTokenError("Invalid access token.")

    try:
        signing_key = _get_jwks_client(jwks_url).get_signing_key_from_jwt(token)
    except PyJWKClientConnectionError:
        raise AuthenticationServiceUnavailableError(
            "Supabase signing keys are temporarily unavailable."
        ) from None
    except PyJWKSetError:
        raise AuthenticationServiceUnavailableError(
            "Supabase signing keys are temporarily unavailable."
        ) from None
    except PyJWKClientError:
        raise InvalidAccessTokenError("Invalid access token.") from None
    except (PyJWTError, OSError, ValueError, TypeError):
        raise AuthenticationServiceUnavailableError(
            "Supabase signing keys are temporarily unavailable."
        ) from None

    try:
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["ES256"],
            issuer=issuer,
            audience=configured_settings.supabase_jwt_audience,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except PyJWTError:
        raise InvalidAccessTokenError("Invalid access token.") from None

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        raise InvalidAccessTokenError("Invalid access token.")
    return claims


_bearer_scheme = HTTPBearer(auto_error=False)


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
