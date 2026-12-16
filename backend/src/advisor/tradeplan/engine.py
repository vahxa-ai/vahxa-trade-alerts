"""Deterministic trade-plan engine (``specs/ARCHITECTURE.md`` §5).

Rules are written for a long position. A short position mirrors them through ``s`` (+1 long, −1 short):
"below" becomes "above", support and resistance swap roles. In this module:

- *protective* levels sit on the stop side (support for a long, resistance for a short)
- *obstacle* levels sit on the target side (resistance for a long, support for a short)
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime

from advisor.tradeplan import defaults as D
from advisor.tradeplan import rounding
from advisor.tradeplan.models import (
    Direction,
    Entry,
    EntryStrategy,
    Horizon,
    MarketContext,
    PlanInputError,
    PlanParams,
    PositionSizing,
    RiskReward,
    ScaleInLeg,
    Stop,
    StopMethod,
    Target,
    TradePlan,
    Trend,
)


@dataclass(frozen=True)
class _Side:
    s: int  # +1 long, −1 short
    protective: tuple[float, ...]  # strongest first
    obstacles: tuple[float, ...]  # strongest first
    swing: float | None  # swing low (long) / swing high (short)
    below: str  # "below" / "above"
    above: str


def _side(direction: Direction, ctx: MarketContext) -> _Side:
    if direction is Direction.long:
        return _Side(1, ctx.support, ctx.resistance, ctx.swing_low, "below", "above")
    return _Side(-1, ctx.resistance, ctx.support, ctx.swing_high, "above", "below")


def _beyond(side: _Side, a: float, b: float) -> bool:
    """True if ``a`` is on the profit side of ``b`` (above it for a long)."""
    return side.s * (a - b) > 0


def data_session(ctx: MarketContext) -> date:
    """The session the context's data belongs to: the UTC date of ``as_of``."""
    return ctx.as_of.astimezone(UTC).date()


def session_close_after(ctx: MarketContext, sessions: int) -> datetime:
    """Close (UTC) of the ``sessions``-th session after the data's session."""
    cal = ctx.calendar
    return cal.close(cal.add_sessions(data_session(ctx), sessions))


def _fmt(x: float, tick: float) -> str:
    decimals = max(0, -int(math.floor(math.log10(tick)))) if tick < 1 else 0
    return f"{x:.{decimals}f}"


# --------------------------------------------------------------------------- validation


def _validate(ctx: MarketContext, params: PlanParams) -> None:
    if not ctx.last_price > 0:
        raise PlanInputError("last price must be positive")
    if not ctx.atr > 0:
        raise PlanInputError("ATR must be positive (not enough price history?)")
    if not ctx.tick_size > 0:
        raise PlanInputError("tick size must be positive")
    if not params.target_r_multiples or any(m <= 0 for m in params.target_r_multiples):
        raise PlanInputError("target R-multiples must be a non-empty list of positive numbers")
    if not 0.5 <= params.risk_modifier <= 1.0:
        raise PlanInputError("risk modifier must be between 0.5 and 1.0")
    if params.atr_multiplier is not None and params.atr_multiplier <= 0:
        raise PlanInputError("ATR multiplier must be positive")
    if params.min_reward_risk < 0:
        raise PlanInputError("minimum reward:risk cannot be negative")


# --------------------------------------------------------------------------- entry


def choose_entry_strategy(direction: Direction, ctx: MarketContext, horizon: Horizon) -> EntryStrategy:
    """Default entry strategy when the caller does not pick one (§5.1, §5.6)."""
    side = _side(direction, ctx)
    price = ctx.last_price
    if horizon in (Horizon.position, Horizon.long_term) and ctx.ema20 is not None:
        return EntryStrategy.scale_in
    if ctx.trend is Trend.range and any(_beyond(side, price, lvl) for lvl in side.protective):
        return EntryStrategy.limit_at_support
    if ctx.consolidating and any(_beyond(side, lvl, price) for lvl in side.obstacles):
        return EntryStrategy.breakout
    if ctx.ema20 is None:
        return EntryStrategy.market
    extension = side.s * (price - ctx.ema20) / ctx.atr  # in ATRs, positive = beyond EMA20 on the profit side
    if extension > D.PULLBACK_ZONE_ATR:
        return EntryStrategy.pullback  # above the zone: wait for the pullback
    if extension < -D.PULLBACK_ZONE_ATR:
        return EntryStrategy.market  # on the wrong side of EMA20: a pullback limit would sit beyond the price
    confident = ctx.confidence is not None and ctx.confidence >= D.MARKET_ENTRY_MIN_CONFIDENCE
    return EntryStrategy.market if confident else EntryStrategy.pullback


def _pullback_zone(side: _Side, ctx: MarketContext) -> tuple[float, float]:
    if ctx.ema20 is None:
        raise PlanInputError("pullback and scale_in entries need EMA20")
    half = D.PULLBACK_ZONE_ATR * ctx.atr
    low, high = ctx.ema20 - half, ctx.ema20 + half
    # Keep the zone on the profit side of the nearest protective level.
    nearest = [lvl for lvl in side.protective if _beyond(side, ctx.last_price, lvl)]
    if nearest:
        if side.s > 0:
            low = min(max(low, max(nearest)), high)
        else:
            high = max(min(high, min(nearest)), low)
    return low, high


def _entry(
    strategy: EntryStrategy, direction: Direction, ctx: MarketContext, horizon: Horizon
) -> tuple[Entry, float]:
    """Return the entry and the price used for risk calculations (both rounded to tick)."""
    side = _side(direction, ctx)
    tick, atr, price = ctx.tick_size, ctx.atr, ctx.last_price
    valid_until = session_close_after(ctx, D.ENTRY_VALID_BARS[horizon])

    if strategy is EntryStrategy.market:
        p = rounding.nearest(price, tick)
        return Entry(strategy, "market", p, valid_until=valid_until), p

    if strategy is EntryStrategy.pullback:
        low, high = _pullback_zone(side, ctx)
        p = rounding.nearest((low + high) / 2, tick)  # midpoint of the unrounded zone
        low, high = rounding.nearest(low, tick), rounding.nearest(high, tick)
        return Entry(strategy, "limit", p, zone_low=low, zone_high=high, valid_until=valid_until), p

    if strategy is EntryStrategy.scale_in:
        low, high = _pullback_zone(side, ctx)
        p = rounding.nearest((low + high) / 2, tick)
        low, high = rounding.nearest(low, tick), rounding.nearest(high, tick)
        first, second = (high, low) if side.s > 0 else (low, high)  # nearer the price first
        legs = (ScaleInLeg(first, 0.5), ScaleInLeg(second, 0.5))
        return Entry(strategy, "limit", p, zone_low=low, zone_high=high, valid_until=valid_until, scale_in=legs), p

    if strategy is EntryStrategy.breakout:
        candidates = [lvl for lvl in side.obstacles if _beyond(side, lvl, price)]
        if not candidates:
            word = "resistance above" if side.s > 0 else "support below"
            raise PlanInputError(f"breakout entry needs a {word} the price")
        level = min(candidates) if side.s > 0 else max(candidates)  # the nearest one
        p = rounding.nearest(level + side.s * D.BREAKOUT_BUFFER_ATR * atr, tick)
        trigger = (
            f"Daily close {side.above} {_fmt(level, tick)} on volume > {D.BREAKOUT_VOLUME_MULTIPLE}x 20d avg"
        )
        return Entry(strategy, "stop", p, trigger=trigger, valid_until=valid_until), p

    if strategy is EntryStrategy.limit_at_support:
        candidates = [lvl for lvl in side.protective if _beyond(side, price, lvl)]
        if not candidates:
            word = "support below" if side.s > 0 else "resistance above"
            raise PlanInputError(f"limit_at_support entry needs a {word} the price")
        level = candidates[0]  # strongest
        p = rounding.nearest(level + side.s * D.SUPPORT_ENTRY_BUFFER_ATR * atr, tick)
        return Entry(strategy, "limit", p, valid_until=valid_until), p

    raise PlanInputError(f"unknown entry strategy {strategy}")


# --------------------------------------------------------------------------- stop


def _stop(
    method: StopMethod,
    direction: Direction,
    ctx: MarketContext,
    params: PlanParams,
    entry: float,
    time_stop_days: int,
    warnings: list[str],
) -> Stop:
    side = _side(direction, ctx)
    atr, s = ctx.atr, side.s
    buffer = D.STOP_BUFFER_ATR * atr
    k = params.atr_multiplier if params.atr_multiplier is not None else D.ATR_STOP_MULTIPLE[params.horizon]
    protective_beyond_entry = [lvl for lvl in side.protective if _beyond(side, entry, lvl)]
    level_name = "support" if s > 0 else "resistance"
    sign = "−" if s > 0 else "+"  # direction of the buffer, as written in the rationale
    swing_name = "swing low" if s > 0 else "swing high"

    def structural() -> tuple[float, str] | None:
        if side.swing is not None and _beyond(side, entry, side.swing):
            return side.swing, swing_name
        if protective_beyond_entry:
            return protective_beyond_entry[0], f"strongest {level_name}"
        return None

    if method is StopMethod.atr:
        raw, why = entry - s * k * atr, f"{k:g}·ATR from entry"
    elif method is StopMethod.swing:
        if side.swing is None or not _beyond(side, entry, side.swing):
            raise PlanInputError(f"swing stop needs a {swing_name} {side.below} the entry")
        raw, why = side.swing - s * buffer, f"{swing_name} {_fmt(side.swing, ctx.tick_size)} {sign} 0.25·ATR"
    elif method is StopMethod.support_resistance:
        if not protective_beyond_entry:
            raise PlanInputError(f"support_resistance stop needs a {level_name} {side.below} the entry")
        lvl = protective_beyond_entry[0]
        raw, why = lvl - s * buffer, f"strongest {level_name} {_fmt(lvl, ctx.tick_size)} {sign} 0.25·ATR"
    elif method is StopMethod.percent:
        p = params.percent_stop
        if p is None or not 0 < p < 1:
            raise PlanInputError("percent stop needs percentStop between 0 and 1 (e.g. 0.07 = 7 %)")
        raw, why = entry * (1 - s * p), f"{p:.1%} from entry"
    elif method is StopMethod.volatility:
        if not ctx.sigma_daily or ctx.sigma_daily <= 0:
            raise PlanInputError("volatility stop needs the daily return volatility")
        dist = D.VOLATILITY_STOP_Z * ctx.sigma_daily * math.sqrt(time_stop_days) * entry
        raw, why = entry - s * dist, f"{D.VOLATILITY_STOP_Z:g}·σ over {time_stop_days} days"
    elif method is StopMethod.composite:
        found = structural()
        if found is None:
            warnings.append("no_structural_level")
            raw, why = entry - s * k * atr, f"no structural level; {k:g}·ATR from entry"
        else:
            lvl, name = found
            raw = lvl - s * buffer
            why = f"{name} {_fmt(lvl, ctx.tick_size)} {sign} 0.25·ATR"
            dist_atr = abs(entry - raw) / atr
            if dist_atr < D.COMPOSITE_MIN_ATR:
                raw = entry - s * D.COMPOSITE_MIN_ATR * atr
                why += f", widened to {D.COMPOSITE_MIN_ATR:g}·ATR"
            elif dist_atr > D.COMPOSITE_MAX_ATR:
                warnings.append("stop_too_wide")
                why += f", {dist_atr:.2f}·ATR is wider than {D.COMPOSITE_MAX_ATR:g}·ATR"
    else:  # pragma: no cover - enum is exhaustive
        raise PlanInputError(f"unknown stop method {method}")

    price = rounding.away_from(entry, raw, ctx.tick_size)
    if not _beyond(side, entry, price):
        raise PlanInputError(f"stop {_fmt(price, ctx.tick_size)} is not {side.below} the entry")
    if price <= 0:
        raise PlanInputError("stop would be at or below zero")
    distance = round(abs(entry - price), 10)  # both are tick-rounded; drop float noise before floor() in sizing
    return Stop(
        price=price,
        method=method,
        distance=distance,
        distance_pct=distance / entry * 100,
        atr_multiple=distance / atr,
        rationale=why,
    )


# --------------------------------------------------------------------------- targets


def _targets(
    direction: Direction, ctx: MarketContext, params: PlanParams, entry: float, risk: float, warnings: list[str]
) -> tuple[Target, ...]:
    side = _side(direction, ctx)
    tick, s = ctx.tick_size, side.s
    snap_buffer = D.TARGET_SNAP_BUFFER_ATR * ctx.atr
    obstacle_name = "resistance" if s > 0 else "support"
    prices: list[tuple[float, str]] = []
    prev = entry

    for m in sorted(params.target_r_multiples):
        raw = entry + s * m * risk
        # Snap back to just before the farthest obstacle between the previous target and this one.
        snaps = [
            lvl - s * snap_buffer
            for lvl in side.obstacles
            if _beyond(side, lvl, prev) and _beyond(side, raw, lvl) and _beyond(side, lvl - s * snap_buffer, prev)
        ]
        if snaps:
            target, basis = (max(snaps) if s > 0 else min(snaps)), obstacle_name
        else:
            target, basis = raw, "r_multiple"
        target = rounding.toward(entry, target, tick)
        if target <= 0:
            warnings.append("target_below_zero_dropped")
            continue
        if not _beyond(side, target, prev):
            continue  # collapsed onto the previous target after snapping or rounding
        prices.append((target, basis))
        prev = target

    if not prices:
        raise PlanInputError("no valid profit target")

    # On longer horizons the analyst target (or DCF fair value) can serve as the final target.
    if params.horizon in (Horizon.position, Horizon.long_term):
        objective, basis = (
            (ctx.analyst_target, "analyst_target") if ctx.analyst_target else (ctx.fair_value, "fair_value")
        )
        before_final = prices[-2][0] if len(prices) > 1 else entry
        if objective and _beyond(side, objective, before_final):
            prices[-1] = (rounding.toward(entry, objective, tick), basis)

    n = len(prices)
    fractions = [round(1 / n, 4)] * n
    fractions[-1] = round(1 - sum(fractions[:-1]), 4)
    return tuple(
        Target(
            label=f"T{i + 1}",
            price=p,
            r_multiple=s * (p - entry) / risk,
            exit_fraction=f,
            basis=basis,
        )
        for i, ((p, basis), f) in enumerate(zip(prices, fractions, strict=True))
    )


# --------------------------------------------------------------------------- quality gates and sizing


def win_probability(ctx: MarketContext) -> float | None:
    if ctx.win_probability is not None:
        return ctx.win_probability
    if ctx.confidence is not None:
        return D.COLD_START_P_BASE + D.COLD_START_P_SLOPE * ctx.confidence
    return None


def _sizing(
    ctx: MarketContext, params: PlanParams, entry: float, risk: float, warnings: list[str]
) -> PositionSizing | None:
    rp = params.risk_profile
    equity = rp.account_equity
    if not equity or equity <= 0:
        return None
    limits = {
        "risk_budget": math.floor(equity * rp.risk_per_trade_pct / 100 / risk),
        "max_position": math.floor(equity * rp.max_position_pct / 100 / entry),
    }
    if ctx.adv20 is not None and ctx.adv20 > 0:
        limits["liquidity"] = math.floor(D.LIQUIDITY_MAX_ADV_FRACTION * ctx.adv20)
    capped_by = min(limits, key=lambda k: limits[k])  # dict order breaks ties
    shares = math.floor(limits[capped_by] * params.risk_modifier)
    if capped_by == "liquidity":
        warnings.append("low_liquidity")
    if shares <= 0:
        warnings.append("position_size_zero")
    notional = shares * entry
    return PositionSizing(
        shares=shares,
        notional=notional,
        risk_amount=shares * risk,
        pct_of_equity=notional / equity * 100,
        capped_by=capped_by,
    )


# Warnings that make a plan not actionable. Others are informational.
BLOCKING_WARNINGS = frozenset(
    {"reward_risk_below_min", "negative_expected_value", "stop_too_wide", "position_size_zero", "short_not_allowed"}
)


def compute_trade_plan(
    direction: Direction,
    ctx: MarketContext,
    params: PlanParams | None = None,
    *,
    now: datetime | None = None,
) -> TradePlan:
    """Compute a full trade plan. Raises ``PlanInputError`` when the inputs cannot produce one.

    ``now`` stamps the plan and enables the ``stale_data`` warning (completed sessions missing
    after ``ctx.as_of``); without it the plan is stamped with the current time and not checked.
    """
    params = params or PlanParams()
    _validate(ctx, params)
    warnings: list[str] = []
    horizon = params.horizon
    side = _side(direction, ctx)
    time_stop_days = params.time_stop_days or D.TIME_STOP_DAYS[horizon]

    if direction is Direction.short and not params.risk_profile.allow_short:
        warnings.append("short_not_allowed")

    strategy = params.entry_strategy or choose_entry_strategy(direction, ctx, horizon)
    entry, entry_price = _entry(strategy, direction, ctx, horizon)
    stop = _stop(params.stop_method, direction, ctx, params, entry_price, time_stop_days, warnings)
    risk = stop.distance
    targets = _targets(direction, ctx, params, entry_price, risk, warnings)

    weighted_rr = sum(t.exit_fraction * t.r_multiple for t in targets)
    if weighted_rr < params.min_reward_risk:
        warnings.append("reward_risk_below_min")
    p = win_probability(ctx)
    ev = p * weighted_rr - (1 - p) if p is not None else None
    if ev is not None and ev <= 0:
        warnings.append("negative_expected_value")

    if ctx.next_earnings is not None:
        window_end = ctx.calendar.add_sessions(data_session(ctx), time_stop_days)
        if data_session(ctx) <= ctx.next_earnings <= window_end:
            warnings.append("earnings_within_horizon")

    # Freshness needs a real clock, so it is only checked when the caller says what time it is.
    if now is not None and ctx.calendar.sessions_missing(data_session(ctx), now) > 0:
        warnings.append("stale_data")

    sizing = _sizing(ctx, params, entry_price, risk, warnings)
    stop_txt = _fmt(stop.price, ctx.tick_size)
    invalidation = f"Daily close {side.below} {stop_txt} before fill"

    return TradePlan(
        symbol=ctx.symbol,
        direction=direction,
        horizon=horizon,
        reference_price=ctx.last_price,
        entry=entry,
        stop=stop,
        targets=targets,
        trailing_stop=params.trailing_stop if params.trailing_stop.enabled else None,
        time_stop_days=time_stop_days,
        risk_reward=RiskReward(
            risk_per_share=risk,
            reward_to_first_target=targets[0].r_multiple,
            weighted_reward_risk=weighted_rr,
            expected_value_r=ev,
            win_probability=p,
        ),
        position_sizing=sizing,
        invalidation=invalidation,
        actionable=not (set(warnings) & BLOCKING_WARNINGS),
        warnings=tuple(dict.fromkeys(warnings)),  # de-duplicated, order kept
        computed_at=now or datetime.now(UTC),
    )
