"""Kafka producer and consumer wrappers.

* Every message is a CloudEvent in binary mode (``common/cloudevents.py``): ``ce_*`` headers, JSON
  value. The key is required: the symbol for market data, the run or job id for workflow events,
  so that ordering is preserved per entity (``specs/asyncapi.yaml``).
* The producer is idempotent (``enable_idempotence``, ``acks=all``): broker retries do not
  duplicate messages.
* Consumers commit offsets only after the handler succeeded: delivery is at-least-once, so
  handlers must be idempotent. A failing handler is retried with exponential backoff and full
  jitter; after ``max_attempts`` the message goes to ``on_exhausted`` (for example to publish
  ``IngestionFailed`` on ``ingestion.dlq``) and is committed. Without ``on_exhausted`` the consumer
  stops without committing, so the message is redelivered after a restart.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from advisor.common.cloudevents import CloudEvent, event_type
from advisor.common.settings import Settings
from advisor.messaging.topics import template_of, topic_name

log = logging.getLogger(__name__)


# -- the parts of aiokafka the wrappers use (fakes implement these in tests) --------------------


class Producer(Protocol):
    async def send_and_wait(
        self, topic: str, value: bytes | None = None, key: bytes | None = None, headers: Any = None
    ) -> Any: ...


class Record(Protocol):
    topic: str
    partition: int
    offset: int
    key: bytes | None
    value: bytes | None
    headers: Any


class Consumer(Protocol):
    async def getmany(self, *partitions: Any, timeout_ms: int = 0, max_records: int | None = None) -> dict: ...

    async def commit(self, offsets: dict | None = None) -> None: ...


# -- configuration ------------------------------------------------------------------------------


def client_options(s: Settings) -> dict[str, Any]:
    """Connection options shared by producers and consumers."""
    opts: dict[str, Any] = {
        "bootstrap_servers": s.kafka_bootstrap_servers,
        "client_id": s.service_name,
        "security_protocol": s.kafka_security_protocol,
    }
    if s.kafka_sasl_mechanism:
        opts["sasl_mechanism"] = s.kafka_sasl_mechanism
        opts["sasl_plain_username"] = s.kafka_sasl_username
        opts["sasl_plain_password"] = s.kafka_sasl_password.get_secret_value() if s.kafka_sasl_password else None
    if s.kafka_security_protocol in ("SSL", "SASL_SSL"):
        from aiokafka.helpers import create_ssl_context

        opts["ssl_context"] = create_ssl_context(cafile=s.kafka_ssl_cafile)
    return opts


def make_producer(s: Settings):
    from aiokafka import AIOKafkaProducer

    return AIOKafkaProducer(**client_options(s), acks="all", enable_idempotence=True, linger_ms=5)


def make_consumer(s: Settings, topics: Iterable[str], group_id: str):
    from aiokafka import AIOKafkaConsumer

    return AIOKafkaConsumer(
        *topics,
        **client_options(s),
        group_id=group_id,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        isolation_level="read_committed",
    )


# -- publishing ---------------------------------------------------------------------------------


class EventPublisher:
    def __init__(self, producer: Producer, *, source: str, type_prefix: str) -> None:
        self.producer = producer
        self.source = source  # e.g. /services/api
        self.type_prefix = type_prefix

    async def publish(
        self,
        template: str,
        data: Any,
        *,
        key: str,
        correlation_id: str | None = None,
        version: int = 1,
        **topic_params: str,
    ) -> CloudEvent:
        """Publish ``data`` as a CloudEvent on the topic ``template`` resolves to; waits for the ack."""
        if not key:
            raise ValueError("a message key is required (symbol, run id or job id)")
        topic = topic_name(template, **topic_params)
        event = CloudEvent(
            type=event_type(self.type_prefix, template.split(".{")[0], version),
            source=self.source,
            data=data,
            correlation_id=correlation_id,
        )
        await self.producer.send_and_wait(topic, value=event.value(), key=key.encode(), headers=event.headers())
        return event


# -- consuming ----------------------------------------------------------------------------------

Handler = Callable[[CloudEvent, Record], Awaitable[None]]
Exhausted = Callable[[CloudEvent, Record, BaseException, int], Awaitable[None]]
Invalid = Callable[[Record, BaseException], Awaitable[None]]


async def _log_invalid(record: Record, error: BaseException) -> None:
    log.error("skipping unreadable message %s[%d]@%d: %s", record.topic, record.partition, record.offset, error)


@dataclass
class RetryPolicy:
    max_attempts: int = 3
    base_s: float = 0.5
    max_s: float = 10.0

    def delay(self, attempt: int) -> float:
        """Full jitter: uniform in [0, min(max, base·2^(attempt-1))]."""
        return random.uniform(0, min(self.max_s, self.base_s * 2 ** (attempt - 1)))  # noqa: S311


class EventConsumer:
    def __init__(
        self,
        consumer: Consumer,
        handler: Handler,
        *,
        retry: RetryPolicy | None = None,
        on_exhausted: Exhausted | None = None,
        on_invalid: Invalid = _log_invalid,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        poll_timeout_ms: int = 1000,
    ) -> None:
        self.consumer = consumer
        self.handler = handler
        self.retry = retry or RetryPolicy()
        self.on_exhausted = on_exhausted
        self.on_invalid = on_invalid
        self.sleep = sleep
        self.poll_timeout_ms = poll_timeout_ms

    async def run(self, stop: asyncio.Event | None = None) -> None:
        """Poll and handle until ``stop`` is set. Raises if a message cannot be handled or parked."""
        stop = stop or asyncio.Event()
        while not stop.is_set():
            await self.poll_once()

    async def poll_once(self) -> int:
        """Handle one batch; returns the number of messages handled. Commits what was handled."""
        batch = await self.consumer.getmany(timeout_ms=self.poll_timeout_ms)
        done: dict[Any, int] = {}
        handled = 0
        try:
            for tp, records in batch.items():
                for record in records:
                    await self._handle(record)
                    done[tp] = record.offset + 1
                    handled += 1
        finally:
            if done:
                await self.consumer.commit(done)
        return handled

    async def _handle(self, record: Record) -> None:
        try:
            template_of(record.topic)
            event = CloudEvent.from_kafka(list(record.headers or ()), record.value or b"null")
        except Exception as e:  # poison message: retrying cannot help
            await self.on_invalid(record, e)
            return
        attempt = 0
        while True:
            attempt += 1
            try:
                await self.handler(event, record)
                return
            except Exception as e:
                if attempt >= self.retry.max_attempts:
                    if self.on_exhausted is None:
                        raise
                    log.warning("giving up on %s after %d attempts: %s", event.id, attempt, e)
                    await self.on_exhausted(event, record, e, attempt)
                    return
                await self.sleep(self.retry.delay(attempt))
