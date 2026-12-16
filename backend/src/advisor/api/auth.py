"""Bearer-token authentication (OIDC access tokens) and role checks.

Roles are hierarchical: ``admin`` ⊃ ``analyst`` ⊃ ``viewer``. Each operation's minimum role is
``x-required-role`` in ``specs/openapi.yaml``; ``tests/api/test_auth.py`` checks the routes against
it. The identity provider is not fixed yet (D7): anything that publishes a JWKS and puts the role
names in a claim works. Keycloak is the local-development default.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from urllib.request import Request as UrlRequest
from urllib.request import urlopen

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from advisor.common.problems import ProblemError
from advisor.common.settings import Settings
from advisor.contracts.rest import Role

log = logging.getLogger(__name__)

ROLE_RANK = {Role.viewer: 1, Role.analyst: 2, Role.admin: 3}


class InvalidToken(Exception):
    """The token is not acceptable. The message is for logs, not for the client."""


class KeysUnavailable(Exception):
    """The signing keys could not be loaded, so no token can be checked."""


@dataclass(frozen=True)
class Principal:
    subject: str
    roles: frozenset[Role]  # effective roles, after applying the hierarchy
    email: str | None = None
    name: str | None = None


def effective_roles(names: Iterable[Any]) -> frozenset[Role]:
    """Known role names in the token → that role and every role below it. Unknown names are ignored."""
    ranks = [ROLE_RANK[Role(n)] for n in names if isinstance(n, str) and n in Role._value2member_map_]
    if not ranks:
        return frozenset()
    top = max(ranks)
    return frozenset(r for r, rank in ROLE_RANK.items() if rank <= top)


def _claim(claims: dict[str, Any], path: str) -> list[Any]:
    value: Any = claims
    for part in path.split("."):
        if not isinstance(value, dict):
            return []
        value = value.get(part)
    if isinstance(value, str):
        return value.split()
    return value if isinstance(value, list) else []


class JwksCache:
    """Signing keys by ``kid``.

    Keys are re-fetched when older than ``ttl_s``, or when a token names a key we do not have (the
    provider rotated keys), but never more than once per ``min_refresh_s``: otherwise tokens with
    made-up key ids would turn every request into a request to the identity provider. If a refresh
    fails, the keys we already have stay in use.
    """

    def __init__(
        self,
        fetch: Callable[[], dict[str, Any]],
        *,
        ttl_s: float = 3600,
        min_refresh_s: float = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._ttl_s = ttl_s
        self._min_refresh_s = min_refresh_s
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None
        self._lock = threading.Lock()

    def get(self, kid: str) -> jwt.PyJWK:
        with self._lock:
            now = self._clock()
            stale = self._fetched_at is None or now - self._fetched_at >= self._ttl_s
            may_refresh = self._attempted_at is None or now - self._attempted_at >= self._min_refresh_s
            if (stale or kid not in self._keys) and may_refresh:
                self._refresh(now)
            key = self._keys.get(kid)
        if key is None:
            raise InvalidToken(f"unknown signing key {kid!r}")
        return key

    def _refresh(self, now: float) -> None:
        self._attempted_at = now
        try:
            jwks = self._fetch()
        except Exception as e:
            if not self._keys:
                raise KeysUnavailable(str(e)) from e
            log.warning("JWKS refresh failed, keeping %d cached keys: %s", len(self._keys), e)
            return
        keys: dict[str, jwt.PyJWK] = {}
        for k in jwks.get("keys", []):
            if not isinstance(k, dict) or not isinstance(k.get("kid"), str) or k.get("use", "sig") != "sig":
                continue
            try:
                keys[k["kid"]] = jwt.PyJWK(k)
            except jwt.PyJWTError:
                continue  # key type or algorithm we do not support
        self._keys = keys
        self._fetched_at = now


def _http_json(url: str) -> dict[str, Any]:
    if urlsplit(url).scheme not in ("https", "http"):
        raise ValueError(f"refusing to fetch {url!r}")
    with urlopen(UrlRequest(url, headers={"Accept": "application/json"}), timeout=5) as resp:  # noqa: S310
        return json.load(resp)


def oidc_jwks_fetcher(issuer: str, jwks_url: str | None = None) -> Callable[[], dict[str, Any]]:
    """Fetch the JWKS, finding its URL through OIDC discovery when not given."""
    url = jwks_url

    def fetch() -> dict[str, Any]:
        nonlocal url
        if url is None:
            doc = _http_json(issuer.rstrip("/") + "/.well-known/openid-configuration")
            if doc.get("issuer") != issuer:
                raise ValueError(f"discovery document is for issuer {doc.get('issuer')!r}, not {issuer!r}")
            url = doc["jwks_uri"]
        return _http_json(url)

    return fetch


class TokenVerifier:
    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        keys: JwksCache,
        roles_claim: str = "realm_access.roles",
        algorithms: Iterable[str] = ("RS256", "ES256"),
        leeway_s: int = 30,
    ) -> None:
        self.issuer = issuer
        self.audience = audience
        self.keys = keys
        self.roles_claim = roles_claim
        self.algorithms = list(algorithms)
        self.leeway_s = leeway_s

    @classmethod
    def from_settings(cls, s: Settings) -> TokenVerifier | None:
        if not (s.auth_issuer and s.auth_audience):
            return None
        if s.environment != "dev" and urlsplit(s.auth_issuer).scheme != "https":
            raise ValueError("auth_issuer must use https outside dev")
        if any(a.lower() == "none" or a.upper().startswith("HS") for a in s.auth_algorithms):
            raise ValueError("auth_algorithms must be asymmetric (RS*, PS*, ES*, EdDSA)")
        return cls(
            issuer=s.auth_issuer,
            audience=s.auth_audience,
            keys=JwksCache(oidc_jwks_fetcher(s.auth_issuer, s.auth_jwks_url)),
            roles_claim=s.auth_roles_claim,
            algorithms=s.auth_algorithms,
            leeway_s=s.auth_leeway_s,
        )

    def verify(self, token: str) -> Principal:
        """Check signature, issuer, audience and lifetime; may block on fetching keys."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as e:
            raise InvalidToken(f"malformed token: {e}") from e
        if header.get("alg") not in self.algorithms:
            raise InvalidToken(f"algorithm {header.get('alg')!r} is not allowed")
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise InvalidToken("token has no key id")
        key = self.keys.get(kid)
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=self.algorithms,
                audience=self.audience,
                issuer=self.issuer,
                leeway=self.leeway_s,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as e:
            raise InvalidToken(str(e)) from e
        typ = claims.get("typ")  # Keycloak marks ID and refresh tokens; only access tokens are accepted
        if typ is not None and str(typ).lower() not in ("bearer", "at+jwt"):
            raise InvalidToken(f"{typ} token is not an access token")
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise InvalidToken("token has no subject")
        email = claims.get("email")
        name = claims.get("name") or claims.get("preferred_username")
        return Principal(
            subject=claims["sub"],
            roles=effective_roles(_claim(claims, self.roles_claim)),
            email=email if isinstance(email, str) else None,
            name=name if isinstance(name, str) else None,
        )


_bearer = HTTPBearer(auto_error=False)
_CHALLENGE = {"WWW-Authenticate": "Bearer"}


async def current_principal(
    request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> Principal:
    verifier: TokenVerifier | None = getattr(request.app.state, "token_verifier", None)
    if verifier is None:
        raise ProblemError(503, "Authentication is not configured")
    if creds is None:
        raise ProblemError(401, "A bearer access token is required", headers=_CHALLENGE)
    try:
        principal = await asyncio.to_thread(verifier.verify, creds.credentials)
    except InvalidToken as e:
        log.info("rejected access token: %s", e)
        raise ProblemError(
            401, "The access token is invalid or expired", headers={"WWW-Authenticate": 'Bearer error="invalid_token"'}
        ) from e
    except KeysUnavailable as e:
        log.error("cannot load token signing keys: %s", e)
        raise ProblemError(503, "Authentication is temporarily unavailable") from e
    request.state.principal = principal
    return principal


def require(role: Role) -> Callable[..., Any]:
    """Dependency: the caller must hold ``role`` (or a higher one)."""

    async def dependency(principal: Principal = Depends(current_principal)) -> Principal:
        if role not in principal.roles:
            raise ProblemError(403, f"This operation requires the {role.value} role")
        return principal

    dependency.required_role = role.value  # read by the spec-conformance test
    return dependency

