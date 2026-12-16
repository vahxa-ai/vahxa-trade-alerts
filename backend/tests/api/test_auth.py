"""Token validation, role checks and the role matrix in the spec. No database needed."""

from __future__ import annotations

from pathlib import Path

import jwt
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from advisor.api import auth
from advisor.api.auth import InvalidToken, JwksCache, KeysUnavailable, TokenVerifier, effective_roles
from advisor.api.main import create_app
from advisor.common.settings import Settings
from advisor.contracts.rest import Role
from advisor.db.engine import connection
from tests.conftest import AUDIENCE, ISSUER, KID

SPEC = yaml.safe_load((Path(__file__).resolve().parents[3] / "specs" / "openapi.yaml").read_text(encoding="utf-8"))
ROLES = ["viewer", "analyst", "admin"]


# --- verifier -------------------------------------------------------------------------------------


def test_valid_token_gives_principal_with_effective_roles(verifier, make_token):
    p = verifier.verify(make_token(["analyst", "default-roles-advisor", "offline_access"]))
    assert p.subject == "user-1"
    assert p.roles == {Role.viewer, Role.analyst}
    assert (p.email, p.name) == ("analyst@example.com", "Test User")


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["admin"], {"viewer", "analyst", "admin"}),
        (["viewer", "admin"], {"viewer", "analyst", "admin"}),
        (["viewer"], {"viewer"}),
        (["Admin", "root", 7], set()),  # role names are case-sensitive; junk is ignored
        ([], set()),
    ],
)
def test_role_hierarchy(names, expected):
    assert {r.value for r in effective_roles(names)} == expected


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "https://evil.test/realms/advisor"},
        {"aud": "some-other-api"},
        {"exp": 1},
        {"exp": None},
        {"iat": None},
        {"sub": None},
        {"sub": ""},
        {"typ": "ID"},
        {"typ": "Refresh"},
        {"nbf": 4_000_000_000},
    ],
    ids=lambda c: next(iter(c.items())).__repr__(),
)
def test_rejected_claims(verifier, make_token, claims):
    with pytest.raises(InvalidToken):
        verifier.verify(make_token(**claims))


def test_clock_skew_leeway(verifier, make_token):
    import time

    now = int(time.time())
    verifier.verify(make_token(exp=now - 10))  # within the 30 s leeway
    with pytest.raises(InvalidToken):
        verifier.verify(make_token(exp=now - 120))


def test_rejects_token_signed_by_another_key(verifier, make_token):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(InvalidToken, match="Signature"):
        verifier.verify(make_token(key=other))


def test_rejects_unsigned_and_symmetric_tokens(verifier, jwks):
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": "x", "iat": 1, "exp": 4_000_000_000}
    unsigned = jwt.encode(claims, None, algorithm="none", headers={"kid": KID})
    with pytest.raises(InvalidToken, match="algorithm"):
        verifier.verify(unsigned)
    # Key confusion: HMAC "signed" with the public key's text must not be accepted.
    hs = jwt.encode(claims, jwks["keys"][0]["n"], algorithm="HS256", headers={"kid": KID})
    with pytest.raises(InvalidToken, match="algorithm"):
        verifier.verify(hs)


@pytest.mark.parametrize("token", ["", "abc", "a.b.c", "Bearer x"])
def test_malformed_tokens(verifier, token):
    with pytest.raises(InvalidToken):
        verifier.verify(token)


def test_missing_kid(verifier, signing_key):
    token = jwt.encode({"sub": "x"}, signing_key, algorithm="RS256")
    with pytest.raises(InvalidToken, match="key id"):
        verifier.verify(token)


def test_roles_claim_path_is_configurable(jwks, make_token):
    v = TokenVerifier(issuer=ISSUER, audience=AUDIENCE, keys=JwksCache(lambda: jwks), roles_claim="groups")
    assert v.verify(make_token([], groups="viewer analyst")).roles == {Role.viewer, Role.analyst}
    assert v.verify(make_token(["admin"])).roles == set()  # realm_access is not consulted


# --- key cache ------------------------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_unknown_kid_refetch_is_rate_limited(jwks):
    calls = []
    clock = Clock()
    cache = JwksCache(lambda: calls.append(1) or jwks, min_refresh_s=60, clock=clock)
    cache.get(KID)
    for _ in range(50):
        with pytest.raises(InvalidToken):
            cache.get("made-up")
    assert len(calls) == 1
    clock.t += 61
    with pytest.raises(InvalidToken):
        cache.get("made-up")
    assert len(calls) == 2


def test_key_rotation_is_picked_up(jwks):
    new_key = {**jwks["keys"][0], "kid": "rotated"}
    served = [jwks, {"keys": [*jwks["keys"], new_key]}]
    clock = Clock()
    cache = JwksCache(lambda: served[0] if clock.t < 1100 else served[1], clock=clock)
    cache.get(KID)
    clock.t = 1100
    assert cache.get("rotated").key_id == "rotated"


def test_refresh_failure_keeps_cached_keys(jwks):
    clock = Clock()
    state = {"fail": False}

    def fetch():
        if state["fail"]:
            raise OSError("idp down")
        return jwks

    cache = JwksCache(fetch, ttl_s=10, clock=clock)
    cache.get(KID)
    state["fail"] = True
    clock.t += 3600
    assert cache.get(KID).key_id == KID


def test_no_keys_at_all_is_unavailable():
    def fetch():
        raise OSError("idp down")

    with pytest.raises(KeysUnavailable):
        JwksCache(fetch).get(KID)


def test_unusable_jwks_entries_are_skipped(jwks):
    good = jwks["keys"][0]
    served = {"keys": [{"kty": "nope", "kid": "x"}, {**good, "use": "enc", "kid": "enc"}, {"kty": "RSA"}, good]}
    cache = JwksCache(lambda: served)
    assert cache.get(KID).key_id == KID
    with pytest.raises(InvalidToken):
        cache.get("enc")


def test_discovery_checks_issuer(monkeypatch):
    docs = {
        f"{ISSUER}/.well-known/openid-configuration": {"issuer": ISSUER, "jwks_uri": "https://idp.test/certs"},
        "https://idp.test/certs": {"keys": []},
        # A discovery document that claims to be for a different issuer (e.g. a misrouted proxy).
        f"{ISSUER}-other/.well-known/openid-configuration": {"issuer": ISSUER, "jwks_uri": "https://idp.test/certs"},
    }
    monkeypatch.setattr(auth, "_http_json", docs.__getitem__)
    assert auth.oidc_jwks_fetcher(ISSUER)() == {"keys": []}
    with pytest.raises(ValueError, match="issuer"):
        auth.oidc_jwks_fetcher(ISSUER + "-other")()


def test_from_settings():
    assert TokenVerifier.from_settings(Settings(auth_issuer=None)) is None
    assert TokenVerifier.from_settings(Settings(auth_issuer=ISSUER, auth_audience=AUDIENCE)) is not None
    with pytest.raises(ValueError, match="https"):
        TokenVerifier.from_settings(Settings(environment="prod", auth_issuer="http://idp", auth_audience=AUDIENCE))
    with pytest.raises(ValueError, match="asymmetric"):
        TokenVerifier.from_settings(Settings(auth_issuer=ISSUER, auth_audience=AUDIENCE, auth_algorithms=["HS256"]))


# --- HTTP -----------------------------------------------------------------------------------------


@pytest.fixture
def app(verifier):
    app = create_app(Settings(database_url=None))
    app.state.token_verifier = verifier
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


def test_no_token_is_401_with_challenge(client):
    r = client.get("/v1/me")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.headers["content-type"] == "application/problem+json"


def test_bad_token_is_401_invalid_token(client, auth_header):
    r = client.get("/v1/me", headers=auth_header("viewer", aud="other"))
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'Bearer error="invalid_token"'
    assert "aud" not in r.json()["detail"].lower()  # the reason is logged, not returned


def test_basic_scheme_is_401(client):
    assert client.get("/v1/me", headers={"Authorization": "Basic dXNlcjpwYXNz"}).status_code == 401


def test_not_configured_is_503():
    client = TestClient(create_app(Settings(database_url=None)))
    assert client.get("/v1/me").status_code == 503


def test_keys_unavailable_is_503(app, make_token):
    def fetch():
        raise OSError("idp down")

    app.state.token_verifier = TokenVerifier(issuer=ISSUER, audience=AUDIENCE, keys=JwksCache(fetch))
    r = TestClient(app).get("/v1/me", headers={"Authorization": f"Bearer {make_token()}"})
    assert r.status_code == 503


def test_health_stays_public(client):
    assert client.get("/v1/health").status_code == 200


def test_me(client, auth_header):
    r = client.get("/v1/me", headers=auth_header("admin"))
    assert r.status_code == 200
    assert r.json() == {"id": "user-1", "email": "analyst@example.com", "name": "Test User",
                        "roles": ["viewer", "analyst", "admin"]}


def test_me_without_roles_or_valid_email(client, auth_header):
    r = client.get("/v1/me", headers=auth_header(email="not-an-email", name=None, preferred_username="svc"))
    assert r.json() == {"id": "user-1", "name": "svc", "roles": []}


# --- spec conformance -----------------------------------------------------------------------------


def _implemented(app):
    for path, methods in app.openapi()["paths"].items():
        for method, op in methods.items():
            yield path, method, op["operationId"]


def test_implemented_operations_match_spec(app):
    for path, method, op_id in _implemented(app):
        assert SPEC["paths"][path][method]["operationId"] == op_id, f"{method} {path}"


def test_every_bearer_operation_declares_a_role():
    for path, methods in SPEC["paths"].items():
        for method, op in methods.items():
            if method == "parameters":
                continue
            needs_bearer = op.get("security", SPEC["security"]) == SPEC["security"]
            assert ("x-required-role" in op) == needs_bearer, f"{method} {path}"
            if needs_bearer:
                assert op["x-required-role"] in [*ROLES, "authenticated"]
                assert "401" in op["responses"]
                assert ("403" in op["responses"]) == (op["x-required-role"] != "authenticated")


def test_routes_enforce_the_spec_roles(app, auth_header):
    """Every implemented operation: no token → 401; a role below the spec's → 403; the spec's role → past auth."""
    app.dependency_overrides[connection] = lambda: None  # stop before the database
    client = TestClient(app, raise_server_exceptions=False)
    checked = 0
    for path, method, op_id in _implemented(app):
        required = SPEC["paths"][path][method].get("x-required-role")
        if required is None:
            continue
        url = path.replace("{symbol}", "TEST")
        call = lambda headers=None, m=method, u=url: client.request(m, u, headers=headers or {})  # noqa: E731
        assert call().status_code == 401, op_id
        allowed = ROLES[ROLES.index(required):] if required in ROLES else ROLES
        for role in ROLES:
            status = call(auth_header(role)).status_code
            if role in allowed:
                assert status not in (401, 403), (op_id, role, status)
            else:
                assert status == 403, (op_id, role, status)
        if required != "authenticated":
            assert call(auth_header(*[])).status_code == 403, op_id  # signed in, no roles
        checked += 1
    assert checked == 4


# --- request validation that happens before the database ------------------------------------------


@pytest.fixture
def viewer_client(app, auth_header):
    app.dependency_overrides[connection] = lambda: None
    c = TestClient(app)
    c.headers.update(auth_header("viewer"))
    return c


@pytest.mark.parametrize(
    "query",
    [
        "names=sma_20&names=bogus_3",
        "names=sma_1",
        "names=" + ",".join(f"sma_{n}" for n in range(2, 15)),
        "names=sma_20&from=2026-02-01T00:00:00Z&to=2026-01-01T00:00:00Z",
        "names=sma_20&from=2026-01-01T00:00:00",  # no offset
        "names=sma_20&interval=2d",
    ],
)
def test_indicator_request_validation(viewer_client, query):
    if "interval=" not in query:
        query += "&interval=1d"
    r = viewer_client.get(f"/v1/market-data/TEST/indicators?{query}")
    assert r.status_code == 400, r.text
    assert r.json()["errors"]


@pytest.mark.parametrize("query", ["", "interval=1d&limit=0", "interval=1d&limit=1001", "interval=1d&adjusted=maybe"])
def test_bars_request_validation(viewer_client, query):
    assert viewer_client.get(f"/v1/market-data/TEST/bars?{query}").status_code == 400


def test_bad_symbol_is_rejected(viewer_client):
    assert viewer_client.get("/v1/market-data/AA%20PL/bars?interval=1d").status_code == 400
