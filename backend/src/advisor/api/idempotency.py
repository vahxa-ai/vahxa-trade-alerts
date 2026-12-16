"""``Idempotency-Key`` for POST requests (``specs/openapi.yaml``, ``specs/ARCHITECTURE.md`` §3).

A client that retries a POST with the same key gets the first response again instead of a second
side effect. Keys are scoped to the caller (the token's subject) and kept for 24 hours.

* Same key, same request, finished: the stored response is replayed with ``Idempotent-Replayed: true``.
* Same key, same request, still running: 409 with ``Retry-After``.
* Same key, different method, path, query or body: 422.
* Responses are stored *before* they are sent, so a crash cannot leave a side effect without its
  record. 5xx responses and transient statuses (408, 409, 425, 429) are not stored: the next retry
  runs the request again. An attempt that never finished (process crash) stops blocking its key
  after ``lock_timeout``.

Requests without the header, and requests whose token is missing or invalid, pass straight through
(the route then answers 401). The middleware is plain ASGI so it can capture the whole response.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from typing import Any, Protocol

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.datastructures import Headers
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from advisor.api.auth import InvalidToken, KeysUnavailable, TokenVerifier
from advisor.common.problems import PROBLEM_JSON, problem_body
from advisor.db.tables import idempotency_record

log = logging.getLogger(__name__)

HEADER = "idempotency-key"
REPLAYED = "Idempotent-Replayed"
MAX_KEY_LENGTH = 128
NOT_STORED = frozenset({408, 409, 425, 429})
_SKIP_HEADERS = frozenset({"content-length", "date", "server", "transfer-encoding"})


class Outcome(Enum):
    new = "new"  # run the request
    replay = "replay"  # send the stored response
    in_progress = "in_progress"
    mismatch = "mismatch"


@dataclass(frozen=True)
class StoredResponse:
    status: int
    headers: list[tuple[str, str]]
    body: bytes


@dataclass(frozen=True)
class Begin:
    outcome: Outcome
    response: StoredResponse | None = None


class IdempotencyStore(Protocol):
    async def begin(
        self, subject: str, key: str, request_hash: bytes, method: str, path: str, ttl: timedelta, lock: timedelta
    ) -> Begin: ...

    async def complete(self, subject: str, key: str, request_hash: bytes, response: StoredResponse) -> None: ...

    async def release(self, subject: str, key: str, request_hash: bytes) -> None: ...


class PostgresIdempotencyStore:
    """``idempotency_record`` rows; each call is its own short transaction."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def begin(
        self, subject: str, key: str, request_hash: bytes, method: str, path: str, ttl: timedelta, lock: timedelta
    ) -> Begin:
        r = idempotency_record.c
        mine = (r.subject == subject) & (r.key == key)
        async with self.engine.begin() as conn:
            await conn.execute(delete(idempotency_record).where(mine, r.expires_at <= func.now()))
            inserted = await conn.execute(_insert_ignore(subject, key, request_hash, method, path, ttl))
            if inserted.first() is not None:
                return Begin(Outcome.new)
            row = (
                await conn.execute(
                    select(r.request_hash, r.state, r.locked_at, r.response_status, r.response_headers,
                           r.response_body, (r.locked_at < func.now() - lock).label("stale"))
                    .where(mine)
                    .with_for_update()
                )
            ).first()
            if row is None:  # expired and deleted by a concurrent request between our statements
                return Begin(Outcome.in_progress)
            if bytes(row.request_hash) != request_hash:
                return Begin(Outcome.mismatch)
            if row.state == "completed":
                headers = [(k, v) for k, v in (row.response_headers or [])]
                return Begin(Outcome.replay, StoredResponse(row.response_status, headers, bytes(row.response_body)))
            if row.stale:  # the attempt that held the key never finished: take over
                await conn.execute(update(idempotency_record).where(mine).values(locked_at=func.now()))
                return Begin(Outcome.new)
            return Begin(Outcome.in_progress)

    async def complete(self, subject: str, key: str, request_hash: bytes, response: StoredResponse) -> None:
        r = idempotency_record.c
        async with self.engine.begin() as conn:
            await conn.execute(
                update(idempotency_record)
                .where(r.subject == subject, r.key == key, r.request_hash == request_hash)
                .values(
                    state="completed",
                    response_status=response.status,
                    response_headers=[list(h) for h in response.headers],
                    response_body=response.body,
                )
            )

    async def release(self, subject: str, key: str, request_hash: bytes) -> None:
        r = idempotency_record.c
        async with self.engine.begin() as conn:
            await conn.execute(
                delete(idempotency_record).where(
                    r.subject == subject, r.key == key, r.request_hash == request_hash, r.state == "in_progress"
                )
            )


def _insert_ignore(subject: str, key: str, request_hash: bytes, method: str, path: str, ttl: timedelta):
    """INSERT … ON CONFLICT DO NOTHING RETURNING key: a row back means this request owns the key."""
    r = idempotency_record.c
    return (
        pg_insert(idempotency_record)
        .values(
            subject=subject,
            key=key,
            request_hash=request_hash,
            method=method,
            path=path,
            state="in_progress",
            expires_at=func.now() + ttl,
        )
        .on_conflict_do_nothing(index_elements=[r.subject, r.key])
        .returning(r.key)
    )


def request_hash(method: str, path: str, query: bytes, body: bytes) -> bytes:
    h = hashlib.sha256()
    for part in (method.encode(), path.encode(), query, body):
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    return h.digest()


def _valid_key(key: str) -> bool:
    return 0 < len(key) <= MAX_KEY_LENGTH and all(0x21 <= ord(ch) <= 0x7E for ch in key)


class IdempotencyMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        store: IdempotencyStore | None = None,
        ttl: timedelta = timedelta(hours=24),
        lock_timeout: timedelta = timedelta(seconds=60),
        max_body_bytes: int = 1_000_000,
    ) -> None:
        self.app = app
        self.store = store  # None: Postgres through app.state.db_engine
        self.ttl = ttl
        self.lock_timeout = lock_timeout
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        key = headers.get(HEADER)
        if key is None:
            await self.app(scope, receive, send)
            return
        if not _valid_key(key):
            detail = f"{HEADER.title()} must be 1-{MAX_KEY_LENGTH} visible ASCII characters"
            await _problem(scope, receive, send, 400, detail)
            return

        state = scope["app"].state
        subject = await _subject(getattr(state, "token_verifier", None), headers.get("authorization"))
        if subject is None:  # the route will reject the request
            await self.app(scope, receive, send)
            return
        store = self.store or _postgres_store(state)
        if store is None:
            await _problem(scope, receive, send, 503, "Idempotency keys need the database, which is not configured")
            return

        body = await _read_body(receive, self.max_body_bytes)
        if body is None:
            await _problem(scope, receive, send, 413, "Request body too large")
            return
        method, path = scope["method"], scope["path"]
        digest = request_hash(method, path, scope.get("query_string", b""), body)

        begin = await store.begin(subject, key, digest, method, path, self.ttl, self.lock_timeout)
        if begin.outcome is Outcome.mismatch:
            await _problem(scope, receive, send, 422, f"{HEADER.title()} was already used for a different request")
            return
        if begin.outcome is Outcome.in_progress:
            await _problem(scope, receive, send, 409, "A request with this Idempotency-Key is still being processed",
                           headers={"Retry-After": "1"})
            return
        if begin.outcome is Outcome.replay:
            assert begin.response is not None
            await _send_stored(begin.response, send, replayed=True)
            return

        try:
            response = await _run(self.app, scope, body, send)
        except BaseException:
            await store.release(subject, key, digest)
            raise
        if response.status >= 500 or response.status in NOT_STORED:
            await store.release(subject, key, digest)
        else:
            await store.complete(subject, key, digest, response)
        await _send_stored(response, send, replayed=False)


def _postgres_store(state: Any) -> IdempotencyStore | None:
    engine = getattr(state, "db_engine", None)
    if engine is None:
        return None
    store = getattr(state, "idempotency_store", None)
    if store is None:
        store = state.idempotency_store = PostgresIdempotencyStore(engine)
    return store


async def _subject(verifier: TokenVerifier | None, authorization: str | None) -> str | None:
    if verifier is None or not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    try:
        return (await asyncio.to_thread(verifier.verify, token.strip())).subject
    except (InvalidToken, KeysUnavailable):
        return None


async def _read_body(receive: Receive, limit: int) -> bytes | None:
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
        if not message.get("more_body", False):
            break
    return b"".join(chunks)


async def _run(app: ASGIApp, scope: Scope, body: bytes, send: Send) -> StoredResponse:
    """Run the request with the buffered body and capture the whole response."""
    sent = False

    async def receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()  # like a client that stays connected
        raise AssertionError("unreachable")

    status = 500
    headers: list[tuple[str, str]] = []
    chunks: list[bytes] = []

    async def capture(message: Message) -> None:
        nonlocal status, headers
        if message["type"] == "http.response.start":
            status = message["status"]
            headers = [
                (k.decode("latin-1"), v.decode("latin-1"))
                for k, v in message.get("headers", [])
                if k.decode("latin-1").lower() not in _SKIP_HEADERS
            ]
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, capture)
    return StoredResponse(status, headers, b"".join(chunks))


async def _send_stored(response: StoredResponse, send: Send, *, replayed: bool) -> None:
    raw = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in response.headers]
    if replayed:
        raw.append((REPLAYED.lower().encode(), b"true"))
    raw.append((b"content-length", str(len(response.body)).encode()))
    await send({"type": "http.response.start", "status": response.status, "headers": raw})
    await send({"type": "http.response.body", "body": response.body, "more_body": False})


async def _problem(
    scope: Scope, receive: Receive, send: Send, status: int, detail: str, headers: dict[str, str] | None = None
) -> None:
    body = problem_body(status, detail=detail, instance=scope["path"])
    response: Response = JSONResponse(body, status_code=status, media_type=PROBLEM_JSON, headers=headers)
    await response(scope, receive, send)
