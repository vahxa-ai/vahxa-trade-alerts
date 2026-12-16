"""Publisher and consumer against a real Kafka broker. Set ADVISOR_TEST_KAFKA (CI does)."""

import asyncio
import os
import uuid

import pytest

from advisor.common.settings import Settings
from advisor.messaging import EventConsumer, EventPublisher, RetryPolicy, make_consumer, make_producer

pytestmark = pytest.mark.anyio

BOOTSTRAP = os.environ.get("ADVISOR_TEST_KAFKA")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def settings():
    if not BOOTSTRAP:
        if os.environ.get("ADVISOR_REQUIRE_KAFKA_TESTS"):
            pytest.fail("ADVISOR_TEST_KAFKA is required when ADVISOR_REQUIRE_KAFKA_TESTS is set")
        pytest.skip("ADVISOR_TEST_KAFKA not set")
    return Settings(kafka_bootstrap_servers=BOOTSTRAP, service_name="advisor-tests")


@pytest.fixture
async def producer(settings):
    p = make_producer(settings)
    await p.start()
    yield p
    await p.stop()


async def consume(settings, topic, handler, *, until, **kw):
    consumer = make_consumer(settings, [topic], group_id=f"test-{uuid.uuid4().hex[:8]}")
    await consumer.start()
    try:
        ec = EventConsumer(consumer, handler, poll_timeout_ms=200, **kw)
        async with asyncio.timeout(30):
            while not until():
                await ec.poll_once()
        return consumer
    finally:
        await consumer.stop()


async def test_publish_and_consume_in_key_order(settings, producer):
    pub = EventPublisher(producer, source="/tests", type_prefix="com.vahxa.advisor")
    run = uuid.uuid4().hex
    for i in range(5):
        await pub.publish("analysis.run.status", {"run": run, "seq": i}, key=run, correlation_id=run)

    seen = []

    async def handler(event, record):
        if event.data["run"] == run:
            seen.append((event.data["seq"], event.correlation_id, event.type, record.key))

    await consume(settings, "analysis.run.status", handler, until=lambda: len(seen) == 5)
    assert [s[0] for s in seen] == [0, 1, 2, 3, 4]
    assert {s[1:] for s in seen} == {(run, "com.vahxa.advisor.analysis.run.status.v1", run.encode())}


async def test_offsets_are_committed_after_handling(settings, producer):
    pub = EventPublisher(producer, source="/tests", type_prefix="p")
    run = uuid.uuid4().hex
    await pub.publish("alert.triggered", {"run": run}, key=run)
    group = f"test-{uuid.uuid4().hex[:8]}"
    got = []

    async def handler(event, record):
        if event.data["run"] == run:
            got.append(record.offset)

    # First member of the group handles the message and commits.
    consumer = make_consumer(settings, ["alert.triggered"], group_id=group)
    await consumer.start()
    try:
        ec = EventConsumer(consumer, handler, poll_timeout_ms=200)
        async with asyncio.timeout(30):
            while not got:
                await ec.poll_once()
    finally:
        await consumer.stop()

    # A new member of the same group starts from the committed offset and must not see it again.
    consumer = make_consumer(settings, ["alert.triggered"], group_id=group)
    await consumer.start()
    try:
        ec = EventConsumer(consumer, handler, poll_timeout_ms=200)
        async with asyncio.timeout(30):
            while not consumer.assignment():
                await ec.poll_once()
        for _ in range(10):
            await ec.poll_once()
    finally:
        await consumer.stop()
    assert len(got) == 1


async def test_exhausted_message_is_parked(settings, producer):
    pub = EventPublisher(producer, source="/tests", type_prefix="p")
    job = uuid.uuid4().hex
    await pub.publish("ingestion.task.{provider}", {"job": job}, key="AAPL", provider="polygon")
    parked = []

    async def failing(event, record):
        if event.data["job"] == job:
            raise RuntimeError("provider down")

    async def on_exhausted(event, record, error, attempts):
        await pub.publish("ingestion.dlq", {"jobId": job, "attempts": attempts, "errorMessage": str(error)},
                          key=job, correlation_id=job)
        parked.append(attempts)

    await consume(settings, "ingestion.task.polygon", failing, until=lambda: parked,
                  retry=RetryPolicy(max_attempts=3, base_s=0.01), on_exhausted=on_exhausted)
    assert parked == [3]

    dlq = []

    async def read_dlq(event, record):
        if event.data.get("jobId") == job:
            dlq.append(event.data)

    await consume(settings, "ingestion.dlq", read_dlq, until=lambda: dlq)
    assert dlq == [{"jobId": job, "attempts": 3, "errorMessage": "provider down"}]
