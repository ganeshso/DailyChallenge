"""Isolated tests for Supabase ES256 verification and the auth dependency."""

import base64
import time
from dataclasses import dataclass
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientConnectionError

from app.api.v1.router import router as api_v1_router
from app.core import security
from app.core.config import Settings
from app.modules.auth import dependencies


@dataclass(frozen=True)
class SigningKeyFixture:
    private_key_pem: bytes
    jwk: dict[str, str]


@pytest.fixture
def signing_key() -> SigningKeyFixture:
    """Generate a local P-256 key pair and public ES256 JWKS entry."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    numbers = private_key.public_key().public_numbers()

    def encode_coordinate(value: int) -> str:
        encoded = base64.urlsafe_b64encode(value.to_bytes(32, "big"))
        return encoded.rstrip(b"=").decode("ascii")

    return SigningKeyFixture(
        private_key_pem=private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
        jwk={
            "kty": "EC",
            "crv": "P-256",
            "use": "sig",
            "alg": "ES256",
            "kid": "test-key-1",
            "x": encode_coordinate(numbers.x),
            "y": encode_coordinate(numbers.y),
        },
    )


@pytest.fixture
def settings() -> Settings:
    """Use a test project URL with the same derived Supabase paths as production."""
    return Settings(
        _env_file=None,
        supabase_url="https://auth.example.test",
        supabase_jwt_audience="authenticated",
    )


def make_token(
    signing_key: SigningKeyFixture,
    settings: Settings,
    *,
    claims: dict[str, Any] | None = None,
    kid: str = "test-key-1",
    private_key_pem: bytes | None = None,
    algorithm: str = "ES256",
) -> str:
    """Create a locally signed token with valid defaults and test overrides."""
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": settings.supabase_issuer,
        "aud": settings.supabase_jwt_audience,
        "sub": "verified-user-123",
        "iat": now,
        "exp": now + 60,
        "role": "authenticated",
    }
    if claims is not None:
        payload.update(claims)
    signing_material: bytes | str = private_key_pem or signing_key.private_key_pem
    if algorithm == "HS256" and private_key_pem is None:
        signing_material = "test-only-hmac-secret-more-than-32-bytes"
    return jwt.encode(
        payload,
        signing_material,
        algorithm=algorithm,
        headers={"kid": kid},
    )


def install_test_jwks(
    monkeypatch: pytest.MonkeyPatch,
    signing_key: SigningKeyFixture,
) -> PyJWKClient:
    """Use PyJWT's real key selection with a locally supplied JWKS document."""
    client = PyJWKClient("https://auth.example.test/auth/v1/.well-known/jwks.json")
    client.fetch_data = lambda: {"keys": [signing_key.jwk]}  # type: ignore[method-assign]
    monkeypatch.setattr(security, "_get_jwks_client", lambda jwks_url: client)
    return client


def make_protected_client() -> TestClient:
    """Build a small test-only route protected by the reusable dependency."""
    test_app = FastAPI()

    @test_app.get("/protected")
    def protected(
        user: dependencies.AuthenticatedUser = Depends(dependencies.get_current_user),
    ):
        return {"user_id": user.user_id}

    return TestClient(test_app)


def make_api_client() -> TestClient:
    """Build a test client with the production versioned API router."""
    test_app = FastAPI()
    test_app.include_router(api_v1_router, prefix="/api/v1")
    return TestClient(test_app)


def test_settings_load_environment_and_derive_issuer_and_jwks_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auth settings use the shared prefix and derive both endpoints."""
    monkeypatch.setenv("DAILY_CHALLENGE_SUPABASE_URL", "https://project.example.test/")
    monkeypatch.setenv("DAILY_CHALLENGE_SUPABASE_JWT_AUDIENCE", "authenticated")

    configured = Settings(_env_file=None)

    assert configured.supabase_issuer == "https://project.example.test/auth/v1"
    assert (
        configured.supabase_jwks_url
        == "https://project.example.test/auth/v1/.well-known/jwks.json"
    )
    assert configured.supabase_jwt_audience == "authenticated"


def test_settings_reject_insecure_remote_url_and_blank_audience() -> None:
    """Supabase URLs require HTTPS except local development and audience is nonblank."""
    with pytest.raises(ValueError):
        Settings(_env_file=None, supabase_url="http://auth.example.test")
    with pytest.raises(ValueError):
        Settings(_env_file=None, supabase_jwt_audience="  ")


def test_valid_es256_token_returns_verified_claims(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
) -> None:
    """The public key selected from JWKS validates a real local ES256 signature."""
    install_test_jwks(monkeypatch, signing_key)
    token = make_token(signing_key, settings)

    claims = security.verify_supabase_access_token(token, settings)

    assert claims["sub"] == "verified-user-123"
    assert claims["role"] == "authenticated"


@pytest.mark.parametrize(
    ("changes", "kid", "algorithm", "expected_message"),
    [
        (
            {"exp": int(time.time()) - 60},
            "test-key-1",
            "ES256",
            "Invalid access token.",
        ),
        (
            {"iss": "https://wrong.example.test/auth/v1"},
            "test-key-1",
            "ES256",
            "Invalid access token.",
        ),
        ({"aud": "other-audience"}, "test-key-1", "ES256", "Invalid access token."),
        ({"sub": None}, "test-key-1", "ES256", "Invalid access token."),
        ({"sub": ""}, "test-key-1", "ES256", "Invalid access token."),
        ({"exp": None}, "test-key-1", "ES256", "Invalid access token."),
        ({}, "unknown-key", "ES256", "Invalid access token."),
        ({}, "test-key-1", "HS256", "Invalid access token."),
    ],
)
def test_invalid_tokens_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
    changes: dict[str, Any],
    kid: str,
    algorithm: str,
    expected_message: str,
) -> None:
    """Expired, incomplete, misbound, unknown-kid, or unsupported tokens fail."""
    install_test_jwks(monkeypatch, signing_key)
    token = make_token(
        signing_key,
        settings,
        claims=changes,
        kid=kid,
        algorithm=algorithm,
    )

    with pytest.raises(security.InvalidAccessTokenError) as error:
        security.verify_supabase_access_token(token, settings)

    assert str(error.value) == expected_message
    assert token not in str(error.value)


def test_missing_subject_and_expiration_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
) -> None:
    """Required claims cannot be omitted from an otherwise signed token."""
    install_test_jwks(monkeypatch, signing_key)

    for missing_claim in ("sub", "exp"):
        claims = {
            "iss": settings.supabase_issuer,
            "aud": settings.supabase_jwt_audience,
            "sub": "verified-user-123",
            "exp": int(time.time()) + 60,
        }
        claims.pop(missing_claim)
        token = jwt.encode(
            claims,
            signing_key.private_key_pem,
            algorithm="ES256",
            headers={"kid": "test-key-1"},
        )
        with pytest.raises(security.InvalidAccessTokenError):
            security.verify_supabase_access_token(token, settings)


def test_malformed_token_is_rejected_without_echoing_input(
    settings: Settings,
) -> None:
    """Malformed token text is never echoed in the verifier exception."""
    sensitive_token = "not-a-jwt.sensitive-token-value"

    with pytest.raises(security.InvalidAccessTokenError) as error:
        security.verify_supabase_access_token(sensitive_token, settings)

    assert str(error.value) == "Invalid access token."
    assert sensitive_token not in str(error.value)


def test_invalid_signature_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
) -> None:
    """A valid kid cannot make a token signed by a different key trustworthy."""
    install_test_jwks(monkeypatch, signing_key)
    other_private_key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    token = make_token(
        signing_key,
        settings,
        private_key_pem=other_private_key,
    )

    with pytest.raises(security.InvalidAccessTokenError):
        security.verify_supabase_access_token(token, settings)


def test_jwks_retrieval_failure_is_sanitized(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
) -> None:
    """JWKS transport errors map to a safe service-unavailable exception."""
    client = install_test_jwks(monkeypatch, signing_key)

    def fail_fetch() -> dict[str, Any]:
        raise PyJWKClientConnectionError("secret-url-and-token")

    client.fetch_data = fail_fetch  # type: ignore[method-assign]
    token = make_token(signing_key, settings)

    with pytest.raises(security.AuthenticationServiceUnavailableError) as error:
        security.verify_supabase_access_token(token, settings)

    assert str(error.value) == "Supabase signing keys are temporarily unavailable."
    assert "secret-url-and-token" not in str(error.value)


def test_unknown_kid_refreshes_cached_jwks_for_key_rotation(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
) -> None:
    """PyJWT refreshes its JWKS cache once when a newly rotated key ID appears."""
    rotated_private_key = ec.generate_private_key(ec.SECP256R1())
    rotated_public_numbers = rotated_private_key.public_key().public_numbers()

    def encode_coordinate(value: int) -> str:
        return base64.urlsafe_b64encode(value.to_bytes(32, "big")).rstrip(b"=").decode()

    rotated_jwk = {
        "kty": "EC",
        "crv": "P-256",
        "use": "sig",
        "alg": "ES256",
        "kid": "rotated-key-2",
        "x": encode_coordinate(rotated_public_numbers.x),
        "y": encode_coordinate(rotated_public_numbers.y),
    }
    client = PyJWKClient("https://auth.example.test/auth/v1/.well-known/jwks.json")
    fetch_count = 0

    def fetch_rotated_jwks() -> dict[str, Any]:
        nonlocal fetch_count
        fetch_count += 1
        keys = [signing_key.jwk] if fetch_count == 1 else [rotated_jwk]
        return {"keys": keys}

    client.fetch_data = fetch_rotated_jwks  # type: ignore[method-assign]
    monkeypatch.setattr(security, "_get_jwks_client", lambda jwks_url: client)
    rotated_pem = rotated_private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    token = make_token(
        signing_key,
        settings,
        kid="rotated-key-2",
        private_key_pem=rotated_pem,
    )

    claims = security.verify_supabase_access_token(token, settings)

    assert claims["sub"] == "verified-user-123"
    assert fetch_count == 2


def test_missing_supabase_configuration_is_explicit_and_safe() -> None:
    """The verifier distinguishes absent configuration without exposing values."""
    with pytest.raises(security.AuthenticationConfigurationError) as error:
        security.verify_supabase_access_token(
            "a.b.c",
            Settings(_env_file=None),
        )

    assert str(error.value) == "Supabase JWT verification is not configured."


def test_dependency_accepts_verified_identity_and_ignores_supplied_role(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
) -> None:
    """The dependency identity comes from sub, not request-supplied values."""
    install_test_jwks(monkeypatch, signing_key)
    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
    token = make_token(signing_key, settings)
    client = make_protected_client()

    response = client.get(
        "/protected?user_id=attacker&role=admin",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json() == {"user_id": "verified-user-123"}


def test_missing_and_malformed_bearer_headers_return_401_with_challenge() -> None:
    """The FastAPI dependency rejects absent or non-Bearer credentials."""
    client = make_protected_client()

    missing = client.get("/protected")
    malformed = client.get("/protected", headers={"Authorization": "Basic abc"})

    for response in (missing, malformed):
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


def test_dependency_maps_invalid_token_without_echoing_token_or_claims(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """HTTP errors and logs never expose a token or its unverified claim values."""
    install_test_jwks(monkeypatch, signing_key)
    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
    token = make_token(
        signing_key,
        settings,
        claims={"private_marker": "do-not-return-this-claim"},
        private_key_pem=ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    response = make_protected_client().get(
        "/protected",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert token not in response.text
    assert "do-not-return-this-claim" not in response.text
    assert token not in caplog.text
    assert "do-not-return-this-claim" not in caplog.text


def test_missing_configuration_and_jwks_failure_return_safe_503(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
) -> None:
    """Auth misconfiguration and JWKS outages produce generic 503 responses."""
    token = make_token(signing_key, settings)
    client = make_protected_client()
    monkeypatch.setattr(dependencies, "get_settings", lambda: Settings(_env_file=None))
    configuration_response = client.get(
        "/protected", headers={"Authorization": f"Bearer {token}"}
    )
    assert configuration_response.status_code == 503
    assert "not configured" in configuration_response.json()["detail"]

    install_test_jwks(monkeypatch, signing_key)
    jwks_client = security._get_jwks_client(settings.supabase_jwks_url or "")

    def fail_fetch() -> dict[str, Any]:
        raise PyJWKClientConnectionError("sensitive jwks failure")

    jwks_client.fetch_data = fail_fetch  # type: ignore[method-assign]
    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
    unavailable_response = client.get(
        "/protected", headers={"Authorization": f"Bearer {token}"}
    )

    assert unavailable_response.status_code == 503
    assert unavailable_response.json() == {
        "detail": "Authentication service is unavailable."
    }
    assert "sensitive jwks failure" not in unavailable_response.text


def test_auth_me_returns_only_verified_user_identity(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
) -> None:
    """The endpoint returns verified sub and ignores client-supplied identity data."""
    install_test_jwks(monkeypatch, signing_key)
    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
    token = make_token(signing_key, settings)

    response = make_api_client().get(
        "/api/v1/auth/me?user_id=attacker&role=admin",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json() == {"user_id": "verified-user-123"}


@pytest.mark.parametrize("path", ["/api/v1/auth/me", "/api/v1/users/me"])
def test_authenticated_endpoints_require_bearer_token(path: str) -> None:
    """The endpoint rejects a request without an Authorization header."""
    response = make_api_client().get(path)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("path", ["/api/v1/auth/me", "/api/v1/users/me"])
def test_authenticated_endpoints_reject_invalid_token(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    path: str,
) -> None:
    """The endpoint maps malformed access tokens to a generic 401 response."""
    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)

    response = make_api_client().get(
        path,
        headers={"Authorization": "Bearer invalid-token-value"},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "Invalid authentication credentials."}


@pytest.mark.parametrize("path", ["/api/v1/auth/me", "/api/v1/users/me"])
def test_authenticated_endpoints_reject_expired_token(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    signing_key: SigningKeyFixture,
    path: str,
) -> None:
    """An expired but correctly signed token cannot access the endpoint."""
    install_test_jwks(monkeypatch, signing_key)
    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
    token = make_token(signing_key, settings, claims={"exp": int(time.time()) - 60})

    response = make_api_client().get(
        path,
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "Invalid authentication credentials."}
