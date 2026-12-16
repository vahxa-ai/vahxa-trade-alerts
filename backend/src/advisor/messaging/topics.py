"""Kafka topic names from ``specs/asyncapi.yaml`` (``tests/messaging`` checks they match)."""

from __future__ import annotations

import re

TOPICS: frozenset[str] = frozenset(
    {
        "ingestion.job.requested",
        "ingestion.task.{provider}",
        "ingestion.job.status",
        "ingestion.dlq",
        "marketdata.bars.raw",
        "marketdata.bars.normalized",
        "marketdata.quotes.live",
        "fundamentals.raw",
        "fundamentals.updated",
        "news.raw",
        "news.enriched",
        "analysis.run.requested",
        "analysis.run.status",
        "agent.task.dispatched.{agentType}",
        "agent.toolcall.log",
        "agent.result.completed",
        "analysis.consolidated",
        "recommendation.created",
        "tradeplan.generated",
        "recommendation.status.changed",
        "alert.triggered",
    }
)

_PARAM = re.compile(r"\{(\w+)\}")
_VALUE = re.compile(r"^[a-z0-9_]+$")
# Templates as patterns: literal parts escaped, each {param} matching one value.
_PATTERNS = {
    t: re.compile("".join(re.escape(part) if i % 2 == 0 else "[a-z0-9_]+" for i, part in enumerate(_PARAM.split(t))))
    for t in TOPICS
    if "{" in t
}


class UnknownTopic(ValueError):
    pass


def topic_name(template: str, **params: str) -> str:
    """Resolve a topic template: ``topic_name("ingestion.task.{provider}", provider="polygon")``."""
    if template not in TOPICS:
        raise UnknownTopic(f"{template!r} is not a topic in asyncapi.yaml")
    needed = set(_PARAM.findall(template))
    if needed != set(params):
        raise ValueError(f"{template!r} needs parameters {sorted(needed)}, got {sorted(params)}")
    for name, value in params.items():
        if not _VALUE.match(value):
            raise ValueError(f"topic parameter {name}={value!r} must match [a-z0-9_]+")
    return _PARAM.sub(lambda m: params[m.group(1)], template)


def template_of(topic: str) -> str:
    """The template a concrete topic name was made from (``ingestion.task.polygon`` → ``ingestion.task.{provider}``)."""
    if topic in TOPICS:
        return topic
    for t, pattern in _PATTERNS.items():
        if pattern.fullmatch(topic):
            return t
    raise UnknownTopic(f"{topic!r} matches no topic in asyncapi.yaml")
