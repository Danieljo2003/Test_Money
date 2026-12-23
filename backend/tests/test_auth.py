from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.core import auth
from app.core.config import Settings


def create_token(private_key, *, audience="https://auth.example.com"):
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": "neon-user-123",
            "iss": "https://auth.example.com",
            "aud": audience,
            "iat": now,
            "exp": now + timedelta(minutes=10),
        },
        private_key,
        algorithm="EdDSA",
        headers={"kid": "test-key"},
    )


def test_verify_neon_access_token_checks_signature_and_claims(monkeypatch):
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()
    fake_client = SimpleNamespace(
        get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=public_key)
    )
    monkeypatch.setattr(auth, "_jwks_client", lambda _url: fake_client)
    settings = Settings(
        NEON_AUTH_BASE_URL="https://auth.example.com/database/auth",
    )

    token = create_token(private_key)

    assert auth.verify_neon_access_token(token, settings) == "neon-user-123"
    with pytest.raises(auth.InvalidNeonToken):
        auth.verify_neon_access_token(
            create_token(private_key, audience="https://other.example.com"),
            settings,
        )


def test_verify_neon_access_token_requires_auth_configuration():
    settings = Settings(NEON_AUTH_BASE_URL="")
    with pytest.raises(auth.NeonAuthConfigurationError):
        auth.verify_neon_access_token("token", settings)
