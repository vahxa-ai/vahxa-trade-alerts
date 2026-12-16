"""Idempotency-Key middleware with an in-memory store (the Postgres store is tested in tests/db)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest
from fastapi import Depends, Request
from fastapi.responses import JSONResponse

from advisor.api.auth import Principal, current_principal
from advisor.api.idempotency import Begin, IdempotencyMiddleware, Outcome
from advisor.api.main import create_app
from advisor.common.settings import Settings

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class MemoryStore:
    """Same decisions as PostgresIdempotencyStore; ``stale`` marks in-progress keys as abandoned."""

    def __init__(self):
        self.rows: dict[tuple[str, str], dict] = {}
        self.stale = False

    async def begin(self, subject, key, request_hash, method, path, ttl, lock):
        row = self.rows.get((subject, key))
        if row is None:
            self.rows[(subject, key)] = {"hash": request_hash, "state": "in_progress"}
            return Begin(Outcome.new)
        if row["hash"] != request_hash:
            return Begin(Outcome.mismatch)
        if row["state"] == "completed":
            return Begin(Outcome.replay, row["response"])
        return Begin(Outcome.new) if self.stale else Begin(Outcome.in_progress)

    async def complete(self, subject, key, request_hash, response):
        self.rows[(subject, key)].update(state="completed", response=response)

    async def release(self, subject, key, request_hash):
        if self.rows.get((subject, key), {}).get("state") == "in_progress":
            del self.rows[(subject, key)]


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def app(verifier, store):
    app = create_app(Settings(database_url=None))
    app.state.token_verifier = verifier
    # The real middleware is already installed; swap its store for the in-memory one.
    app.user_middleware = [m for m in app.user_middleware if m.cls is not IdempotencyMiddleware]
    app.add_middleware(IdempotencyMiddleware, store=store, ttl=timedelta(hours=1))
    app.state.calls = 0
    app.state.gate = None
    app.state.started = asyncio.Event()

    @app.post("/test/orders", status_code=201)
    async def create_order(request: Request, principal: Principal = Depends(current_principal)):
        app.state.calls += 1
        app.state.started.set()
        if app.state.gate is not None:
            await app.state.gate.wait()
        body = await request.json()
        if body.get("fail") == 500:
            return JSONResponse({"error": "boom"}, status_code=500)
        if body.get("fail") == 429:
            return JSONResponse({"error": "slow down"}, status_code=429)
        if body.get("fail") == "raise":
            raise RuntimeError("handler crashed")
        return JSONResponse({"order": app.state.calls, "by": principal.subject}, status_code=201,
                            headers={"Location": f"/test/orders/{app.state.calls}"})

    return app


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def hdr(auth_header, key="key-1", sub="user-1"):
    return {**auth_header("analyst", sub=sub), "Idempotency-Key": key}


async def test_retry_replays_the_first_response(client, app, auth_header):
    first = await client.post("/test/orders", json={"qty": 1}, headers=hdr(auth_header))
    again = await client.post("/test/orders", json={"qty": 1}, headers=hdr(auth_header))
    assert first.status_code == again.status_code == 201
    assert first.json() == again.json() == {"order": 1, "by": "user-1"}
    assert again.headers["location"] == "/test/orders/1"
    assert again.headers["idempotent-replayed"] == "true" and "idempotent-replayed" not in first.headers
    assert app.state.calls == 1


async def test_without_key_every_request_runs(client, app, auth_header):
    for _ in range(2):
        await client.post("/test/orders", json={"qty": 1}, headers=auth_header("analyst"))
    assert app.state.calls == 2


async def test_same_key_different_request_is_422(client, app, auth_header):
    await client.post("/test/orders", json={"qty": 1}, headers=hdr(auth_header))
    r = await client.post("/test/orders", json={"qty": 2}, headers=hdr(auth_header))
    assert r.status_code == 422 and r.headers["content-type"] == "application/problem+json"
    r = await client.post("/test/orders?dry=1", json={"qty": 1}, headers=hdr(auth_header))
    assert r.status_code == 422
    assert app.state.calls == 1


async def test_keys_are_per_caller(client, app, auth_header):
    a = await client.post("/test/orders", json={}, headers=hdr(auth_header, sub="alice"))
    b = await client.post("/test/orders", json={}, headers=hdr(auth_header, sub="bob"))
    assert (a.json()["by"], b.json()["by"]) == ("alice", "bob")
    assert app.state.calls == 2


async def test_concurrent_duplicate_is_409(client, app, auth_header):
    app.state.gate = asyncio.Event()
    first = asyncio.create_task(client.post("/test/orders", json={}, headers=hdr(auth_header)))
    await asyncio.wait_for(app.state.started.wait(), 5)
    dup = await client.post("/test/orders", json={}, headers=hdr(auth_header))
    assert dup.status_code == 409 and dup.headers["retry-after"] == "1"
    app.state.gate.set()
    assert (await first).status_code == 201
    assert (await client.post("/test/orders", json={}, headers=hdr(auth_header))).headers["idempotent-replayed"]


async def test_abandoned_attempt_can_be_taken_over(client, app, store, auth_header):
    store.rows[("user-1", "key-1")] = {"hash": None, "state": "in_progress"}
    await client.post("/test/orders", json={}, headers=hdr(auth_header, key="other"))  # learn the hash format
    store.rows[("user-1", "key-1")]["hash"] = store.rows[("user-1", "other")]["hash"]
    store.stale = True
    r = await client.post("/test/orders", json={}, headers=hdr(auth_header))
    assert r.status_code == 201 and "idempotent-replayed" not in r.headers


@pytest.mark.parametrize("fail", [500, 429, "raise"])
async def test_failures_are_not_stored(client, app, store, auth_header, fail):
    r1 = await client.post("/test/orders", json={"fail": fail}, headers=hdr(auth_header))
    r2 = await client.post("/test/orders", json={"fail": fail}, headers=hdr(auth_header))
    assert r1.status_code == r2.status_code == (500 if fail == "raise" else fail)
    assert "idempotent-replayed" not in r2.headers
    assert app.state.calls == 2 and store.rows == {}


@pytest.mark.parametrize("key", [b"", b"x" * 129, b"has space", "naïve".encode()])
async def test_invalid_keys(client, auth_header, key):
    r = await client.post("/test/orders", json={}, headers={**auth_header("analyst"), "Idempotency-Key": key})
    assert r.status_code == 400


async def test_unauthenticated_requests_pass_through_to_401(client, app):
    r = await client.post("/test/orders", json={}, headers={"Idempotency-Key": "k"})
    assert r.status_code == 401 and app.state.calls == 0


async def test_body_too_large(client, app, auth_header):
    r = await client.post("/test/orders", content=b"x" * 1_000_001, headers=hdr(auth_header))
    assert r.status_code == 413 and app.state.calls == 0


async def test_get_ignores_the_header(client, auth_header):
    r = await client.get("/v1/me", headers=hdr(auth_header))
    assert r.status_code == 200


async def test_no_store_without_database(verifier, auth_header):
    app = create_app(Settings(database_url=None))
    app.state.token_verifier = verifier
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/v1/trade-plans/compute", json={}, headers=hdr(auth_header))
    assert r.status_code == 503
