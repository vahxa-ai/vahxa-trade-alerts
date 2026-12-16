"""CloudEvents 1.0 envelope for Kafka messages (binary content mode).

``specs/asyncapi.yaml`` requires the headers ``ce_id``, ``ce_type``, ``ce_source``, ``ce_time`` and
``ce_specversion`` on every message, plus ``ce_correlationid`` (run or job id) and the W3C
``traceparent`` when there is an active trace.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from opentelemetry import propagate

SPEC_VERSION = "1.0"
_TOPIC_RE = re.compile(r"^[a-z0-9]+(\.[a-z0-9_{}]+)*$")


def event_type(prefix: str, topic: str, version: int = 1) -> str:
    """``com.vahxa.advisor`` + ``analysis.run.requested`` → ``com.vahxa.advisor.analysis.run.requested.v1``."""
    if not _TOPIC_RE.match(topic):
        raise ValueError(f"not a valid topic name: {topic!r}")
    if version < 1:
        raise ValueError("version must be >= 1")
    return f"{prefix}.{topic}.v{version}"


@dataclass(frozen=True)
class CloudEvent:
    type: str
    source: str
    data: Any
    correlation_id: str | None = None
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    time: datetime = field(default_factory=lambda: datetime.now(UTC))
    traceparent: str | None = None

    def headers(self) -> list[tuple[str, bytes]]:
        """Kafka headers. Includes ``traceparent`` from the active OpenTelemetry context if none was set."""
        h: dict[str, str] = {
            "ce_specversion": SPEC_VERSION,
            "ce_id": self.id,
            "ce_type": self.type,
            "ce_source": self.source,
            "ce_time": self.time.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "content-type": "application/json",
        }
        if self.correlation_id:
            h["ce_correlationid"] = self.correlation_id
        traceparent = self.traceparent
        if traceparent is None:
            carrier: dict[str, str] = {}
            propagate.inject(carrier)
            traceparent = carrier.get("traceparent")
        if traceparent:
            h["traceparent"] = traceparent
        return [(k, v.encode()) for k, v in h.items()]

    def value(self) -> bytes:
        return json.dumps(self.data, separators=(",", ":"), default=_json_default).encode()

    @classmethod
    def from_kafka(cls, headers: list[tuple[str, bytes]] | None, value: bytes) -> CloudEvent:
        h = {k: v.decode() for k, v in (headers or [])}
        missing = [k for k in ("ce_id", "ce_type", "ce_source", "ce_time", "ce_specversion") if k not in h]
        if missing:
            raise ValueError(f"missing CloudEvents headers: {', '.join(missing)}")
        if h["ce_specversion"] != SPEC_VERSION:
            raise ValueError(f"unsupported ce_specversion {h['ce_specversion']!r}")
        return cls(
            id=h["ce_id"],
            type=h["ce_type"],
            source=h["ce_source"],
            time=datetime.fromisoformat(h["ce_time"].replace("Z", "+00:00")),
            correlation_id=h.get("ce_correlationid"),
            traceparent=h.get("traceparent"),
            data=json.loads(value) if value else None,
        )


def _json_default(o: Any) -> Any:
    if isinstance(o, datetime):
        return o.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(o, uuid.UUID):
        return str(o)
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json", by_alias=True, exclude_none=True)
    raise TypeError(f"{type(o).__name__} is not JSON serializable")
