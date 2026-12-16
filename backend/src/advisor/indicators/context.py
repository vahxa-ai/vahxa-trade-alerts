"""Build the trade-plan engine's ``MarketContext`` from daily bars.

This is how ``POST /v1/trade-plans/compute`` gets ATR, EMA20, levels and swing points without an
analysis run. During an analysis run the technical agent's ``levels`` can override the levels found
here.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import numpy as np

from advisor.calendars import NYSE, TradingCalendar
from advisor.indicators import core
from advisor.indicators.bars import Bars, InsufficientHistory
from advisor.indicators.levels import last_swing, support_resistance, swing_points
from advisor.tradeplan.models import MarketContext, Trend

MIN_BARS = 30  # ATR(14) plus enough bars for swing points and levels
TREND_ADX_MIN = 20.0  # below this ADX the market is treated as range-bound
CONSOLIDATION_BARS = 10
CONSOLIDATION_MAX_RANGE_ATR = 2.0  # the last 10 bars span at most 2·ATR …
CONSOLIDATION_LEVEL_ATR = 1.0  # … with a support or resistance level within 1·ATR of the close
SWING_STRENGTH = 3
LEVEL_LOOKBACK = 250


def _last(x: np.ndarray) -> float | None:
    v = float(x[-1])
    return None if np.isnan(v) else v


def classify_trend(close: float, ema20: float | None, ema50: float | None, ema200: float | None,
                   adx: float | None) -> Trend | None:
    """EMA stack plus ADX: up / down when the stack is aligned and ADX ≥ 20, range when ADX < 20."""
    if adx is None or ema20 is None or ema50 is None:
        return None
    if adx < TREND_ADX_MIN:
        return Trend.range
    if close > ema20 > ema50 and (ema200 is None or ema50 > ema200):
        return Trend.up
    if close < ema20 < ema50 and (ema200 is None or ema50 < ema200):
        return Trend.down
    return None  # trending but the stack is mixed


def market_context(
    symbol: str,
    bars: Bars,
    *,
    last_price: float | None = None,
    as_of: datetime | None = None,
    tick_size: float = 0.01,
    analyst_target: float | None = None,
    fair_value: float | None = None,
    next_earnings: date | None = None,
    confidence: float | None = None,
    win_probability: float | None = None,
    calibrated: bool = False,
    calendar: TradingCalendar = NYSE,
) -> MarketContext:
    """Derive everything the engine needs from daily bars (oldest first)."""
    if len(bars) < MIN_BARS:
        raise InsufficientHistory(f"need at least {MIN_BARS} daily bars, have {len(bars)}")
    h, lo, c, v = bars.high, bars.low, bars.close, bars.volume
    price = last_price if last_price is not None else float(c[-1])

    atr = _last(core.atr(h, lo, c, 14))
    if not atr:
        raise InsufficientHistory("ATR(14) is zero or unavailable")
    ema20 = _last(core.ema(c, 20))
    ema50 = _last(core.ema(c, 50)) if len(c) >= 50 else None
    ema200 = _last(core.ema(c, 200)) if len(c) >= 200 else None
    adx = _last(core.adx(h, lo, c, 14)["adx"])

    levels = support_resistance(bars, atr, lookback=LEVEL_LOOKBACK, strength=SWING_STRENGTH)
    support = tuple(lv.price for lv in levels.support)
    resistance = tuple(lv.price for lv in levels.resistance)

    window = bars.tail(min(LEVEL_LOOKBACK, len(bars)))
    swings = swing_points(window.high, window.low, SWING_STRENGTH)
    sl, sh = last_swing(swings, "low"), last_swing(swings, "high")

    recent = bars.tail(CONSOLIDATION_BARS)
    tight = float(recent.high.max() - recent.low.min()) <= CONSOLIDATION_MAX_RANGE_ATR * atr
    near_level = any(abs(lvl - price) <= CONSOLIDATION_LEVEL_ATR * atr for lvl in support + resistance)

    if as_of is None:
        as_of = bars.t[-1].astype("datetime64[us]").item().replace(tzinfo=UTC)

    return MarketContext(
        symbol=symbol,
        last_price=price,
        atr=atr,
        as_of=as_of,
        ema20=ema20,
        support=support,
        resistance=resistance,
        swing_low=sl.price if sl else None,
        swing_high=sh.price if sh else None,
        trend=classify_trend(price, ema20, ema50, ema200, adx),
        consolidating=tight and near_level,
        sigma_daily=_last(core.log_return_std(c, 20)),
        adv20=_last(core.sma(v, 20)),
        tick_size=tick_size,
        analyst_target=analyst_target,
        fair_value=fair_value,
        next_earnings=next_earnings,
        win_probability=win_probability,
        confidence=confidence,
        calibrated=calibrated,
        calendar=calendar,
    )
