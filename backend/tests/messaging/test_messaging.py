"""Kafka wrappers against in-memory fakes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from advisor.common.cloudevents import CloudEvent
from advisor.common.settings import Settings
from advisor.messaging import TOPICS, EventConsumer, EventPublisher, RetryPolicy, UnknownTopic, template_of, topic_name
from advisor.messaging.kafka import client_options

pytestmark = pytest.mark.anyio

ASYNCAPI = yaml.safe_load((Path(__file__).resolve().parents[3] / "specs" / "asyncapi.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def anyio_backend():
    return "asyncio"


# -- topics ---------------------------------------------------------------------------------------


async def test_topics_match_asyncapi_kafka_channels():
    kafka = {
        c["address"]
        for c in ASYNCAPI["channels"].values()
        if any(s["$ref"].endswith("/kafka-prod") for s in c.get("servers", [{"$ref": "#/servers/kafka-prod"}]))
    }
    assert TOPICS == kafka


async def test_topic_templates():
    assert topic_name("ingestion.task.{provider}", provider="polygon") == "ingestion.task.polygon"
    assert template_of("ingestion.task.polygon") == "ingestion.task.{provider}"
    assert template_of("agent.task.dispatched.risk") == "agent.task.dispatched.{agentType}"
    with pytest.raises(UnknownTopic):
        topic_name("no.such.topic")
    with pytest.raises(UnknownTopic):
        template_of("ingestion.task.a.b")
    with pytest.raises(ValueError, match="needs parameters"):
        topic_name("ingestion.task.{provider}")
    with pytest.raises(ValueError, match="must match"):
        topic_name("ingestion.task.{provider}", provider="Poly gon")


# -- publisher ------------------------------------------------------------------------------------


class FakeProducer:
    def __init__(self):
        self.sent = []

    async def send_and_wait(self, topic, value=None, key=None, headers=None):
        self.sent.append((topic, key, value, headers))


async def test_publish_sends_a_cloudevent():
    producer = FakeProducer()
    pub = EventPublisher(producer, source="/services/api", type_prefix="com.vahxa.advisor")
    event = await pub.publish("analysis.run.requested", {"runId": "r1"}, key="r1", correlation_id="r1")
    topic, key, value, headers = producer.sent[0]
    assert (topic, key, json.loads(value)) == ("analysis.run.requested", b"r1", {"runId": "r1"})
    h = dict(headers)
    assert h["ce_type"] == b"com.vahxa.advisor.analysis.run.requested.v1"
    assert h["ce_source"] == b"/services/api" and h["ce_correlationid"] == b"r1"
    assert h["ce_id"] == event.id.encode()
    assert CloudEvent.from_kafka(headers, value).data == {"runId": "r1"}


async def test_publish_to_templated_topic_and_key_required():
    producer = FakeProducer()
    pub = EventPublisher(producer, source="/s", type_prefix="p")
    await pub.publish("ingestion.task.{provider}", {}, key="AAPL", provider="polygon", version=2)
    assert producer.sent[0][0] == "ingestion.task.polygon"
    assert dict(producer.sent[0][3])["ce_type"] == b"p.ingestion.task.v2"
    with pytest.raises(ValueError, match="key"):
        await pub.publish("alert.triggered", {}, key="")


# -- consumer -------------------------------------------------------------------------------------


@dataclass
class Rec:
    topic: str
    partition: int
    offset: int
    key: bytes | None
    value: bytes | None
    headers: list


def rec(offset, data, topic="alert.triggered", partition=0, headers=None):
    ev = CloudEvent(type="t", source="s", data=data, correlation_id="c")
    return Rec(topic, partition, offset, b"k", ev.value(), headers if headers is not None else ev.headers())


class FakeConsumer:
    def __init__(self, *batches):
        self.batches = list(batches)
        self.commits = []

    async def getmany(self, *partitions, timeout_ms=0, max_records=None):
        return self.batches.pop(0) if self.batches else {}

    async def commit(self, offsets=None):
        self.commits.append(dict(offsets))


class Sleeps(list):
    async def __call__(self, s):
        self.append(s)


async def test_handles_and_commits_next_offsets():
    seen = []

    async def handler(event, record):
        seen.append(event.data)

    c = FakeConsumer({"tp0": [rec(5, 1), rec(6, 2)], "tp1": [rec(9, 3, partition=1)]})
    assert await EventConsumer(c, handler).poll_once() == 3
    assert seen == [1, 2, 3]
    assert c.commits == [{"tp0": 7, "tp1": 10}]


async def test_retries_with_backoff_then_succeeds():
    calls = []

    async def flaky(event, record):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("transient")

    sleeps = Sleeps()
    c = FakeConsumer({"tp": [rec(0, "x")]})
    await EventConsumer(c, flaky, retry=RetryPolicy(max_attempts=3, base_s=1, max_s=10), sleep=sleeps).poll_once()
    assert len(calls) == 3 and c.commits == [{"tp": 1}]
    assert len(sleeps) == 2 and 0 <= sleeps[0] <= 1 and 0 <= sleeps[1] <= 2


async def test_exhausted_goes_to_callback_and_is_committed():
    parked = []

    async def failing(event, record):
        raise ValueError("bad data")

    async def on_exhausted(event, record, error, attempts):
        parked.append((event.data, str(error), attempts, record.offset))

    c = FakeConsumer({"tp": [rec(0, "a"), rec(1, "b")]})
    consumer = EventConsumer(c, failing, retry=RetryPolicy(max_attempts=2), on_exhausted=on_exhausted, sleep=Sleeps())
    await consumer.poll_once()
    assert parked == [("a", "bad data", 2, 0), ("b", "bad data", 2, 1)]
    assert c.commits == [{"tp": 2}]


async def test_without_callback_failure_stops_and_commits_only_what_was_handled():
    async def handler(event, record):
        if event.data == "bad":
            raise RuntimeError("boom")

    c = FakeConsumer({"tp": [rec(0, "ok"), rec(1, "bad"), rec(2, "later")]})
    with pytest.raises(RuntimeError, match="boom"):
        await EventConsumer(c, handler, retry=RetryPolicy(max_attempts=1), sleep=Sleeps()).poll_once()
    assert c.commits == [{"tp": 1}]  # "bad" and "later" are redelivered after a restart


async def test_unreadable_messages_are_skipped():
    bad = []

    async def on_invalid(record, error):
        bad.append((record.offset, type(error).__name__))

    async def handler(event, record):
        raise AssertionError("must not be called")

    c = FakeConsumer({"tp": [rec(0, 1, headers=[]), rec(1, 1, topic="unknown.topic")]})
    await EventConsumer(c, handler, on_invalid=on_invalid).poll_once()
    assert bad == [(0, "ValueError"), (1, "UnknownTopic")]
    assert c.commits == [{"tp": 2}]


async def test_empty_poll_commits_nothing():
    c = FakeConsumer({})
    assert await EventConsumer(c, None).poll_once() == 0
    assert c.commits == []


def test_retry_delay_is_capped_full_jitter():
    p = RetryPolicy(base_s=0.5, max_s=2)
    for attempt in range(1, 10):
        assert 0 <= p.delay(attempt) <= min(2, 0.5 * 2 ** (attempt - 1))


def test_client_options():
    plain = client_options(Settings(kafka_bootstrap_servers="k:9092"))
    assert plain == {"bootstrap_servers": "k:9092", "client_id": "advisor-api", "security_protocol": "PLAINTEXT"}
    secure = client_options(Settings(kafka_security_protocol="SASL_SSL", kafka_sasl_mechanism="SCRAM-SHA-512",
                                     kafka_sasl_username="svc", kafka_sasl_password="pw"))
    assert secure["sasl_plain_password"] == "pw" and "ssl_context" in secure
