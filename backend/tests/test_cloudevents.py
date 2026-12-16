import uuid
from datetime import UTC, datetime

import pytest

from advisor.common.cloudevents import CloudEvent, event_type


def test_event_type():
    assert event_type("com.vahxa.advisor", "analysis.run.requested") == "com.vahxa.advisor.analysis.run.requested.v1"
    assert event_type("p", "alert.triggered", 2) == "p.alert.triggered.v2"
    with pytest.raises(ValueError):
        event_type("p", "Not A Topic")
    with pytest.raises(ValueError):
        event_type("p", "alert.triggered", 0)


def test_round_trip_through_kafka_headers():
    run_id = uuid.uuid4()
    ev = CloudEvent(
        type="com.vahxa.advisor.analysis.run.requested.v1",
        source="/services/api",
        correlation_id=str(run_id),
        time=datetime(2026, 12, 15, 21, 0, tzinfo=UTC),
        data={"runId": run_id, "symbols": ["NVDA"], "at": datetime(2026, 12, 15, tzinfo=UTC)},
    )
    headers = dict(ev.headers())
    assert headers["ce_specversion"] == b"1.0"
    assert headers["ce_time"] == b"2026-12-15T21:00:00Z"
    assert headers["ce_correlationid"] == str(run_id).encode()

    back = CloudEvent.from_kafka(ev.headers(), ev.value())
    assert back.id == ev.id
    assert back.type == ev.type
    assert back.time == ev.time
    assert back.correlation_id == str(run_id)
    assert back.data == {"runId": str(run_id), "symbols": ["NVDA"], "at": "2026-12-15T00:00:00Z"}


def test_missing_required_headers_rejected():
    with pytest.raises(ValueError, match="ce_type"):
        CloudEvent.from_kafka([("ce_id", b"1"), ("ce_source", b"/x"), ("ce_time", b"2026-01-01T00:00:00Z"),
                               ("ce_specversion", b"1.0")], b"{}")


def test_wrong_specversion_rejected():
    ev = CloudEvent(type="t", source="/s", data={})
    headers = [(k, b"0.3" if k == "ce_specversion" else v) for k, v in ev.headers()]
    with pytest.raises(ValueError, match="specversion"):
        CloudEvent.from_kafka(headers, ev.value())


def test_explicit_traceparent_is_kept():
    tp = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    ev = CloudEvent(type="t", source="/s", data=None, traceparent=tp)
    assert dict(ev.headers())["traceparent"] == tp.encode()
