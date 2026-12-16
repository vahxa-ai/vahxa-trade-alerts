"""Price bars as column arrays (the shape every indicator works on)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import numpy as np


class InsufficientHistory(ValueError):
    """Not enough bars for the requested computation (the API answers 422)."""


@dataclass(frozen=True)
class Bars:
    """OHLCV bars in ascending time order. All arrays have the same length."""

    t: np.ndarray  # datetime64[us], UTC
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray

    def __post_init__(self) -> None:
        n = len(self.t)
        for name in ("open", "high", "low", "close", "volume"):
            if len(getattr(self, name)) != n:
                raise ValueError(f"{name} has {len(getattr(self, name))} values, expected {n}")
        if n > 1 and not np.all(self.t[1:] > self.t[:-1]):
            raise ValueError("bars must be in strictly ascending time order")
        if np.any(self.high < self.low):
            raise ValueError("bar with high < low")

    def __len__(self) -> int:
        return len(self.t)

    @classmethod
    def from_records(cls, rows: Iterable[Mapping[str, Any]]) -> Bars:
        """From dicts shaped like the API's ``Bar`` (``t, o, h, l, c, v``)."""
        rows = list(rows)

        def col(key: str) -> np.ndarray:
            return np.array([float(r[key]) for r in rows], dtype=float)

        return cls(
            t=np.array([_ts(r["t"]) for r in rows], dtype="datetime64[us]"),
            open=col("o"),
            high=col("h"),
            low=col("l"),
            close=col("c"),
            volume=col("v"),
        )

    def tail(self, n: int) -> Bars:
        return Bars(self.t[-n:], self.open[-n:], self.high[-n:], self.low[-n:], self.close[-n:], self.volume[-n:])


def _ts(v: Any) -> np.datetime64:
    """Datetime or ISO-8601 string → naive UTC ``datetime64[us]``. Naive inputs are taken as UTC."""
    if not isinstance(v, datetime):
        v = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    if v.tzinfo is not None:
        v = v.astimezone(UTC).replace(tzinfo=None)
    return np.datetime64(v, "us")
