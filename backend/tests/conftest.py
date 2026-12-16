"""Shared fixtures: a test identity provider that signs access tokens with a local key."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Iterable
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from advisor.api.auth import JwksCache, TokenVerifier

ISSUER = "https://idp.test/realms/advisor"
AUDIENCE = "advisor-api"
KID = "test-key-1"


@pytest.fixture(scope="session")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def jwks(signing_key) -> dict[str, Any]:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    return {"keys": [{**jwk, "kid": KID, "use": "sig", "alg": "RS256"}]}


@pytest.fixture(scope="session")
def make_token(signing_key) -> Callable[..., str]:
    """``make_token(roles, **claim_overrides)``; a claim set to ``None`` is left out."""

    def make(roles: Iterable[str] = ("viewer",), *, key=None, headers: dict | None = None, **claims: Any) -> str:
        now = int(time.time())
        body = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": "user-1",
            "iat": now,
            "exp": now + 300,
            "typ": "Bearer",
            "email": "analyst@example.com",
            "name": "Test User",
            "realm_access": {"roles": list(roles)},
            "jti": uuid.uuid4().hex,
        }
        body.update(claims)
        body = {k: v for k, v in body.items() if v is not None}
        return jwt.encode(body, key or signing_key, algorithm="RS256", headers={"kid": KID, **(headers or {})})

    return make


@pytest.fixture
def verifier(jwks) -> TokenVerifier:
    return TokenVerifier(issuer=ISSUER, audience=AUDIENCE, keys=JwksCache(lambda: jwks))


@pytest.fixture
def auth_header(make_token) -> Callable[..., dict[str, str]]:
    def header(*roles: str, **claims: Any) -> dict[str, str]:
        return {"Authorization": f"Bearer {make_token(roles, **claims)}"}

    return header
