"""PostgresIdempotencyStore on a real database. Each test uses its own subject, so no cleanup needed."""

import asyncio
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from advisor.api.idempotency import Outcome, PostgresIdempotencyStore, StoredResponse, request_hash

pytestmark = pytest.mark.anyio

TTL, LOCK = timedelta(hours=1), timedelta(seconds=60)
H1 = request_hash("POST", "/v1/x", b"", b'{"a":1}')
H2 = request_hash("POST", "/v1/x", b"", b'{"a":2}')
RESPONSE = StoredResponse(201, [("content-type", "application/json"), ("location", "/v1/x/1")], b'{"id":1}')


@pytest.fixture
async def store(database_url):
    engine = create_async_engine(database_url, poolclass=NullPool)
    yield PostgresIdempotencyStore(engine)
    await engine.dispose()


@pytest.fixture
def sub():
    return f"user-{uuid.uuid4().hex[:8]}"


async def begin(store, sub, h=H1, ttl=TTL, lock=LOCK, key="k"):
    return await store.begin(sub, key, h, "POST", "/v1/x", ttl, lock)


async def test_new_then_in_progress_then_replay(store, sub):
    assert (await begin(store, sub)).outcome is Outcome.new
    assert (await begin(store, sub)).outcome is Outcome.in_progress
    await store.complete(sub, "k", H1, RESPONSE)
    again = await begin(store, sub)
    assert again.outcome is Outcome.replay and again.response == RESPONSE


async def test_mismatch(store, sub):
    await begin(store, sub)
    assert (await begin(store, sub, h=H2)).outcome is Outcome.mismatch
    await store.complete(sub, "k", H1, RESPONSE)
    assert (await begin(store, sub, h=H2)).outcome is Outcome.mismatch


async def test_release_frees_the_key(store, sub):
    await begin(store, sub)
    await store.release(sub, "k", H1)
    assert (await begin(store, sub, h=H2)).outcome is Outcome.new


async def test_release_never_drops_a_completed_record(store, sub):
    await begin(store, sub)
    await store.complete(sub, "k", H1, RESPONSE)
    await store.release(sub, "k", H1)
    assert (await begin(store, sub)).outcome is Outcome.replay


async def test_stale_attempt_is_taken_over(store, sub):
    await begin(store, sub)
    await asyncio.sleep(0.05)
    assert (await begin(store, sub, lock=timedelta(milliseconds=10))).outcome is Outcome.new
    assert (await begin(store, sub)).outcome is Outcome.in_progress  # the takeover holds the lock again


async def test_expired_record_is_replaced(store, sub):
    await begin(store, sub, ttl=timedelta(milliseconds=1))
    await store.complete(sub, "k", H1, RESPONSE)
    await asyncio.sleep(0.05)
    assert (await begin(store, sub, h=H2)).outcome is Outcome.new


async def test_keys_are_per_subject(store, sub):
    await begin(store, sub)
    assert (await begin(store, sub + "-other")).outcome is Outcome.new


async def test_concurrent_begins_have_one_winner(store, sub):
    outcomes = await asyncio.gather(*(begin(store, sub) for _ in range(10)))
    assert sorted(o.outcome.value for o in outcomes) == ["in_progress"] * 9 + ["new"]


async def test_key_length_is_enforced_by_the_table(store, sub):
    with pytest.raises(Exception, match="check constraint"):
        await begin(store, sub, key="x" * 129)
    async with store.engine.connect() as c:
        n = await c.execute(text("SELECT count(*) FROM idempotency_record WHERE subject = :s"), {"s": sub})
        assert n.scalar() == 0
