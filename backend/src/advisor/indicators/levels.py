"""Swing points and support/resistance levels (``swing_points``, ``find_support_resistance``).

Deterministic and explainable:

1. A **swing high** at bar i has a high above the highs of the ``strength`` bars on each side
   (ties on the left count as lower, so a flat top yields one pivot). Swing lows mirror this.
   A pivot is only confirmed once ``strength`` bars exist after it.
2. **Levels** come from clustering the swing prices in the lookback window: walking the sorted
   prices, a price joins the current cluster while it is within ``tolerance_atr``·ATR of the
   cluster's lowest price (so a cluster is never wider than the tolerance). The level price is
   the mean of the cluster.
3. **Strength** is the recency-weighted touch count, Σ 0.5^(age / half_life), normalized so the
   strongest level is 1.0. Levels below the last close are support, levels above are resistance;
   each list is ordered strongest first, which is what the trade-plan engine expects.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from advisor.indicators.bars import Bars, InsufficientHistory


@dataclass(frozen=True)
class SwingPoint:
    index: int
    price: float
    kind: str  # "high" | "low"


@dataclass(frozen=True)
class Level:
    price: float
    touches: int
    strength: float  # 0–1, 1 = strongest level found
    last_touch_index: int


@dataclass(frozen=True)
class Levels:
    support: tuple[Level, ...]  # strongest first
    resistance: tuple[Level, ...]  # strongest first


def swing_points(high: np.ndarray, low: np.ndarray, strength: int = 3) -> list[SwingPoint]:
    """Confirmed swing highs and lows, in time order."""
    if strength < 1:
        raise ValueError("strength must be >= 1")
    n = len(high)
    out: list[SwingPoint] = []
    for i in range(strength, n - strength):
        left_h, right_h = high[i - strength : i], high[i + 1 : i + 1 + strength]
        if high[i] >= left_h.max() and high[i] > right_h.max():
            out.append(SwingPoint(i, float(high[i]), "high"))
        left_l, right_l = low[i - strength : i], low[i + 1 : i + 1 + strength]
        if low[i] <= left_l.min() and low[i] < right_l.min():
            out.append(SwingPoint(i, float(low[i]), "low"))
    return out


def last_swing(points: list[SwingPoint], kind: str) -> SwingPoint | None:
    for p in reversed(points):
        if p.kind == kind:
            return p
    return None


def support_resistance(
    bars: Bars,
    atr: float,
    *,
    lookback: int = 250,
    strength: int = 3,
    tolerance_atr: float = 0.5,
    half_life: float = 60.0,
    max_levels: int = 5,
) -> Levels:
    """Support and resistance levels around the last close, strongest first."""
    if not atr > 0:
        raise ValueError("ATR must be positive")
    if len(bars) < 2 * strength + 1:
        raise InsufficientHistory(f"need at least {2 * strength + 1} bars, have {len(bars)}")
    window = bars.tail(min(lookback, len(bars)))
    last = len(window) - 1
    points = swing_points(window.high, window.low, strength)
    if not points:
        return Levels((), ())

    points = sorted(points, key=lambda p: p.price)
    clusters: list[list[SwingPoint]] = [[points[0]]]
    for p in points[1:]:
        if p.price - clusters[-1][0].price <= tolerance_atr * atr:  # cluster width ≤ tolerance, no chaining
            clusters[-1].append(p)
        else:
            clusters.append([p])

    raw = []
    for c in clusters:
        score = sum(0.5 ** ((last - p.index) / half_life) for p in c)
        raw.append((float(np.mean([p.price for p in c])), len(c), score, max(p.index for p in c)))
    top = max(score for _, _, score, _ in raw)
    offset = len(bars) - len(window)  # report indexes into the full bar series
    levels = [Level(round(price, 6), touches, score / top, idx + offset) for price, touches, score, idx in raw]

    close = float(bars.close[-1])
    by_strength = sorted(levels, key=lambda lv: (-lv.strength, -lv.touches, lv.price))
    support = tuple(lv for lv in by_strength if lv.price < close)[:max_levels]
    resistance = tuple(lv for lv in by_strength if lv.price > close)[:max_levels]
    return Levels(support, resistance)
