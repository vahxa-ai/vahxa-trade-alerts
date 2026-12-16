"""Opaque, signed cursors for keyset pagination (``cursor`` / ``nextCursor`` in the REST API).

A cursor carries the sort key of the last row returned. It is HMAC-signed so a client cannot
craft one to read past filters, and versioned so the format can change later.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

from advisor.common.problems import ProblemError

_VERSION = 1
_SIG_BYTES = 16


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def encode_cursor(position: dict[str, Any], secret: str) -> str:
    payload = json.dumps({"v": _VERSION, "p": position}, separators=(",", ":"), sort_keys=True).encode()
    sig = hmac.new(secret.encode(), payload, hashlib.sha256).digest()[:_SIG_BYTES]
    return _b64e(sig + payload)


def decode_cursor(cursor: str, secret: str) -> dict[str, Any]:
    """Return the position, or raise a 400 problem if the cursor is malformed or was tampered with."""
    try:
        raw = _b64d(cursor)
    except (ValueError, TypeError) as exc:
        raise ProblemError(400, "Invalid cursor") from exc
    sig, payload = raw[:_SIG_BYTES], raw[_SIG_BYTES:]
    expected = hmac.new(secret.encode(), payload, hashlib.sha256).digest()[:_SIG_BYTES]
    if len(sig) != _SIG_BYTES or not hmac.compare_digest(sig, expected):
        raise ProblemError(400, "Invalid cursor")
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise ProblemError(400, "Invalid cursor") from exc
    if data.get("v") != _VERSION or not isinstance(data.get("p"), dict):
        raise ProblemError(400, "Cursor from an incompatible version; restart from the first page")
    return data["p"]
