"""Each entry strategy, stop method, gate and sizing rule on its own."""

from dataclasses import replace
from datetime import date

import pytest

from advisor.tradeplan import (
    Direction,
    EntryStrategy,
    Horizon,
    PlanInputError,
    PlanParams,
    RiskProfile,
    StopMethod,
    Trend,
    choose_entry_strategy,
    compute_trade_plan,
    rounding,
)

L, S = Direction.long, Direction.short


def plan(ctx, direction=L, **kw):
    return compute_trade_plan(direction, ctx, PlanParams(**kw), now=ctx.as_of)


# ---------------------------------------------------------------- rounding


def test_rounding_directions():
    assert rounding.nearest(97.375, 0.01) == 97.38
    assert rounding.away_from(98.0, 95.175, 0.01) == 95.17  # long stop rounds down
    assert rounding.away_from(98.0, 100.825, 0.01) == 100.83  # short stop rounds up
    assert rounding.toward(98.0, 102.245, 0.01) == 102.24  # long target rounds down
    assert rounding.toward(98.0, 93.755, 0.01) == 93.76  # short target rounds up
    assert rounding.nearest(12.37, 0.05) == 12.35
    with pytest.raises(ValueError):
        rounding.nearest(1.0, 0)


# ---------------------------------------------------------------- entries


def test_market_entry(example_ctx):
    p = plan(example_ctx, entry_strategy=EntryStrategy.market)
    assert (p.entry.order_type, p.entry.price) == ("market", 100.0)


def test_breakout_entry_uses_nearest_resistance(example_ctx):
    p = plan(example_ctx, entry_strategy=EntryStrategy.breakout)
    assert p.entry.order_type == "stop"
    assert p.entry.price == 104.25  # 104 + 0.1·2.5
    assert p.entry.trigger == "Daily close above 104.00 on volume > 1.5x 20d avg"


def test_limit_at_support_uses_strongest_support(example_ctx):
    ctx = replace(example_ctx, support=(91.2, 96.0))  # strongest first
    p = plan(ctx, entry_strategy=EntryStrategy.limit_at_support, stop_method=StopMethod.atr)
    assert p.entry.price == 91.45  # 91.2 + 0.25


def test_pullback_zone_clipped_above_nearest_support(example_ctx):
    ctx = replace(example_ctx, support=(97.6,), swing_low=95.8)
    p = plan(ctx, entry_strategy=EntryStrategy.pullback)
    assert p.entry.zone_low == 97.6
    assert p.entry.zone_high == 98.63
    assert p.entry.price == 98.11  # midpoint of 97.6 … 98.625


def test_scale_in_legs(example_ctx):
    p = plan(example_ctx, entry_strategy=EntryStrategy.scale_in)
    assert [(leg.price, leg.fraction) for leg in p.entry.scale_in] == [(98.63, 0.5), (97.38, 0.5)]
    assert p.entry.price == 98.0


def test_entry_errors(example_ctx):
    with pytest.raises(PlanInputError, match="resistance above"):
        plan(replace(example_ctx, resistance=(90.0,)), entry_strategy=EntryStrategy.breakout)
    with pytest.raises(PlanInputError, match="support below"):
        plan(replace(example_ctx, support=()), entry_strategy=EntryStrategy.limit_at_support)
    with pytest.raises(PlanInputError, match="EMA20"):
        plan(replace(example_ctx, ema20=None), entry_strategy=EntryStrategy.pullback)


@pytest.mark.parametrize(
    ("changes", "horizon", "expected"),
    [
        ({}, Horizon.swing, EntryStrategy.pullback),  # 0.8·ATR above EMA20
        ({}, Horizon.position, EntryStrategy.scale_in),
        ({"trend": Trend.range}, Horizon.swing, EntryStrategy.limit_at_support),
        ({"consolidating": True}, Horizon.swing, EntryStrategy.breakout),
        ({"last_price": 98.5, "confidence": 0.8}, Horizon.swing, EntryStrategy.market),  # in the zone, confident
        ({"last_price": 98.5, "confidence": 0.5}, Horizon.swing, EntryStrategy.pullback),  # in the zone, not
        ({"last_price": 96.5}, Horizon.swing, EntryStrategy.market),  # below EMA20 for a long
        ({"ema20": None}, Horizon.swing, EntryStrategy.market),
    ],
)
def test_default_entry_strategy(example_ctx, changes, horizon, expected):
    assert choose_entry_strategy(L, replace(example_ctx, **changes), horizon) is expected


# ---------------------------------------------------------------- stops


def test_atr_stop_uses_horizon_default_or_explicit_multiple(example_ctx):
    assert plan(example_ctx, stop_method=StopMethod.atr).stop.price == 93.0  # 98 − 2·2.5
    assert plan(example_ctx, stop_method=StopMethod.atr, horizon=Horizon.intraday,
                entry_strategy=EntryStrategy.pullback).stop.price == 95.5
    assert plan(example_ctx, stop_method=StopMethod.atr, atr_multiplier=1.5).stop.price == 94.25


def test_swing_and_support_stops(example_ctx):
    assert plan(example_ctx, stop_method=StopMethod.swing).stop.price == 95.17
    assert plan(example_ctx, stop_method=StopMethod.support_resistance).stop.price == 95.37  # 96 − 0.625


def test_percent_stop(example_ctx):
    assert plan(example_ctx, stop_method=StopMethod.percent, percent_stop=0.05).stop.price == 93.1
    with pytest.raises(PlanInputError, match="percentStop"):
        plan(example_ctx, stop_method=StopMethod.percent)


def test_volatility_stop(example_ctx):
    ctx = replace(example_ctx, sigma_daily=0.01)
    # 2 · 0.01 · √10 · 98 = 6.198 → 98 − 6.198 = 91.80 (rounded down)
    assert plan(ctx, stop_method=StopMethod.volatility).stop.price == 91.8
    with pytest.raises(PlanInputError, match="volatility"):
        plan(example_ctx, stop_method=StopMethod.volatility)


def test_composite_widens_tight_stop_to_one_atr(example_ctx):
    ctx = replace(example_ctx, swing_low=97.5)  # 97.5 − 0.625 = 96.875, only 0.45·ATR from 98
    p = plan(ctx)
    assert p.stop.price == 95.5  # 98 − 1·ATR
    assert "widened" in p.stop.rationale


def test_composite_too_wide_is_not_actionable(example_ctx):
    ctx = replace(example_ctx, swing_low=89.0, support=())
    p = plan(ctx)
    assert "stop_too_wide" in p.warnings
    assert not p.actionable


def test_composite_without_structure_falls_back_to_atr(example_ctx):
    ctx = replace(example_ctx, swing_low=None, support=(), resistance=())  # no snapping, so R:R stays ≥ 2
    p = plan(ctx)
    assert p.stop.price == 93.0
    assert "no_structural_level" in p.warnings
    assert p.actionable  # informational only


def test_swing_stop_needs_swing_low(example_ctx):
    with pytest.raises(PlanInputError, match="swing low"):
        plan(replace(example_ctx, swing_low=None), stop_method=StopMethod.swing)


# ---------------------------------------------------------------- targets and gates


def test_targets_snap_to_farthest_resistance_in_range(example_ctx):
    ctx = replace(example_ctx, resistance=(101.0,))
    p = plan(ctx)
    assert p.targets[0].price == 100.75  # T1 raw 102.245, snaps to 101 − 0.25
    assert p.targets[0].basis == "resistance"


def test_reward_risk_gate(example_ctx):
    p = plan(example_ctx, min_reward_risk=2.5)
    assert "reward_risk_below_min" in p.warnings
    assert not p.actionable


def test_negative_ev_gate(example_ctx):
    p = plan(replace(example_ctx, win_probability=0.3))  # 0.3·2.03 − 0.7 < 0
    assert "negative_expected_value" in p.warnings
    assert not p.actionable


def test_no_probability_means_no_ev(example_ctx):
    p = plan(replace(example_ctx, win_probability=None))
    assert p.risk_reward.expected_value_r is None
    assert p.actionable


def test_analyst_target_replaces_final_target_on_long_horizons(example_ctx):
    ctx = replace(example_ctx, analyst_target=115.0)
    p = plan(ctx, horizon=Horizon.position, entry_strategy=EntryStrategy.pullback)
    assert (p.targets[-1].price, p.targets[-1].basis) == (115.0, "analyst_target")
    assert plan(ctx, horizon=Horizon.swing).targets[-1].basis != "analyst_target"


def test_three_targets_split_evenly(example_ctx):
    p = plan(replace(example_ctx, resistance=()), target_r_multiples=(1.0, 2.0, 3.0), min_reward_risk=0)
    assert [t.exit_fraction for t in p.targets] == [0.3333, 0.3333, 0.3334]
    assert sum(t.exit_fraction for t in p.targets) == pytest.approx(1.0)


def test_earnings_within_horizon_warns(example_ctx):
    p = plan(replace(example_ctx, next_earnings=date(2026, 12, 18)))
    assert "earnings_within_horizon" in p.warnings
    assert p.actionable  # the consolidation veto decides; the plan only warns
    assert "earnings_within_horizon" not in plan(replace(example_ctx, next_earnings=date(2027, 2, 1))).warnings


# ---------------------------------------------------------------- sizing


def test_no_equity_means_no_sizing(example_ctx):
    assert plan(example_ctx).position_sizing is None


def test_risk_budget_cap_and_risk_modifier(example_ctx):
    rp = RiskProfile(account_equity=100_000, risk_per_trade_pct=0.5, max_position_pct=100)
    p = plan(example_ctx, risk_profile=rp)
    assert (p.position_sizing.shares, p.position_sizing.capped_by) == (176, "risk_budget")  # 500 / 2.83
    p = plan(example_ctx, risk_profile=rp, risk_modifier=0.5)
    assert p.position_sizing.shares == 88


def test_liquidity_cap(example_ctx):
    ctx = replace(example_ctx, adv20=5_000)
    p = plan(ctx, risk_profile=RiskProfile(account_equity=100_000))
    assert (p.position_sizing.shares, p.position_sizing.capped_by) == (50, "liquidity")
    assert "low_liquidity" in p.warnings


def test_zero_shares_not_actionable(example_ctx):
    p = plan(example_ctx, risk_profile=RiskProfile(account_equity=50))
    assert p.position_sizing.shares == 0
    assert not p.actionable


# ---------------------------------------------------------------- short side and input validation


def test_short_requires_permission(example_ctx):
    ctx = replace(example_ctx, ema20=102.0, swing_high=104.2)
    p = plan(ctx, S)
    assert "short_not_allowed" in p.warnings and not p.actionable
    p = plan(ctx, S, risk_profile=RiskProfile(allow_short=True))
    assert "short_not_allowed" not in p.warnings
    assert p.stop.price > p.entry.price > p.targets[0].price


@pytest.mark.parametrize(
    ("changes", "params", "match"),
    [
        ({"atr": 0.0}, {}, "ATR"),
        ({"last_price": -1.0}, {}, "price"),
        ({}, {"target_r_multiples": ()}, "R-multiples"),
        ({}, {"target_r_multiples": (1.0, -2.0)}, "R-multiples"),
        ({}, {"risk_modifier": 1.5}, "risk modifier"),
    ],
)
def test_invalid_inputs(example_ctx, changes, params, match):
    with pytest.raises(PlanInputError, match=match):
        plan(replace(example_ctx, **changes), **params)


# --- exchange calendar ----------------------------------------------------------------------------


def _ctx_at(example_ctx, as_of, **kw):
    from dataclasses import replace

    return replace(example_ctx, as_of=as_of, **kw)


def test_entry_expiry_skips_exchange_holidays(example_ctx):
    from datetime import UTC, datetime

    from advisor.tradeplan import Direction, compute_trade_plan

    ctx = _ctx_at(example_ctx, datetime(2026, 12, 21, 21, tzinfo=UTC))  # Monday before Christmas
    plan = compute_trade_plan(Direction.long, ctx)
    # Swing: 5 sessions = Dec 22, 23, 24 (early close), 28, 29. Weekdays alone would give Dec 28.
    assert plan.entry.valid_until == datetime(2026, 12, 29, 21, tzinfo=UTC)


def test_entry_expiry_on_an_early_close(example_ctx):
    from datetime import UTC, datetime

    from advisor.tradeplan import Direction, compute_trade_plan

    # Thursday Nov 19 + 5 sessions: 20, 23, 24, 25, (26 Thanksgiving) 27 → Friday, 13:00 ET
    ctx = _ctx_at(example_ctx, datetime(2026, 11, 19, 21, tzinfo=UTC))
    assert compute_trade_plan(Direction.long, ctx).entry.valid_until == datetime(2026, 11, 27, 18, tzinfo=UTC)


def test_crypto_calendar_counts_every_day(example_ctx):
    from datetime import UTC, datetime

    from advisor.calendars import ALWAYS_OPEN
    from advisor.tradeplan import Direction, compute_trade_plan

    ctx = _ctx_at(example_ctx, datetime(2026, 12, 21, 21, tzinfo=UTC), calendar=ALWAYS_OPEN)
    assert compute_trade_plan(Direction.long, ctx).entry.valid_until == datetime(2026, 12, 27, tzinfo=UTC)


def test_earnings_window_counts_sessions(example_ctx):
    from datetime import UTC, date, datetime

    from advisor.tradeplan import Direction, compute_trade_plan

    as_of = datetime(2026, 12, 21, 21, tzinfo=UTC)
    # Swing time stop = 10 sessions → Jan 6, 2027 (skipping Christmas and New Year's Day).
    inside = _ctx_at(example_ctx, as_of, next_earnings=date(2027, 1, 6))
    outside = _ctx_at(example_ctx, as_of, next_earnings=date(2027, 1, 7))
    assert "earnings_within_horizon" in compute_trade_plan(Direction.long, inside).warnings
    assert "earnings_within_horizon" not in compute_trade_plan(Direction.long, outside).warnings


def test_stale_data_warning(example_ctx):
    from datetime import UTC, datetime

    from advisor.tradeplan import Direction, compute_trade_plan

    ctx = _ctx_at(example_ctx, datetime(2026, 12, 18, 21, tzinfo=UTC))  # Friday's bar
    fresh = compute_trade_plan(Direction.long, ctx, now=datetime(2026, 12, 21, 20, 59, tzinfo=UTC))
    stale = compute_trade_plan(Direction.long, ctx, now=datetime(2026, 12, 21, 21, 1, tzinfo=UTC))
    unchecked = compute_trade_plan(Direction.long, ctx)
    assert "stale_data" not in fresh.warnings
    assert "stale_data" in stale.warnings
    assert stale.actionable == fresh.actionable  # informational, not blocking
    assert "stale_data" not in unchecked.warnings
