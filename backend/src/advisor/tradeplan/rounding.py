"""Price rounding to the instrument's tick size.

Rule: round so the plan is never more aggressive than computed.
- stops round **away** from the entry (wider risk, never narrower)
- targets round **toward** the entry (closer, never further)
- entries, zones and other prices round to the nearest tick (half up)

Risk per share, R-multiples and sizing are computed from the rounded prices, so every number in a
plan agrees with the prices shown.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal


def _q(x: float, tick: float, mode: str) -> float:
    if tick <= 0:
        raise ValueError("tick size must be positive")
    # Through str(round(...)) so float noise (95.17499999) does not decide the rounding.
    d = Decimal(str(round(x, 10))) / Decimal(str(tick))
    return float(d.quantize(Decimal(1), rounding=mode) * Decimal(str(tick)))


def nearest(x: float, tick: float) -> float:
    return _q(x, tick, ROUND_HALF_UP)


def down(x: float, tick: float) -> float:
    return _q(x, tick, ROUND_FLOOR)


def up(x: float, tick: float) -> float:
    return _q(x, tick, ROUND_CEILING)


def away_from(entry: float, x: float, tick: float) -> float:
    """Round ``x`` (a stop) away from ``entry``."""
    return down(x, tick) if x < entry else up(x, tick)


def toward(entry: float, x: float, tick: float) -> float:
    """Round ``x`` (a target) toward ``entry``."""
    return down(x, tick) if x > entry else up(x, tick)
