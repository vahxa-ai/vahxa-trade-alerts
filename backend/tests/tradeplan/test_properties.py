"""Invariants that must hold for any valid input, long or short."""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from advisor.tradeplan import (
    Direction,
    EntryStrategy,
    Horizon,
    MarketContext,
    PlanInputError,
    PlanParams,
    RiskProfile,
    StopMethod,
    compute_trade_plan,
)
from advisor.tradeplan.engine import BLOCKING_WARNINGS

AS_OF = datetime(2026, 12, 15, 21, tzinfo=UTC)
TICK = 0.01

prices = st.floats(min_value=5, max_value=500, allow_nan=False).map(lambda x: round(x, 2))


@st.composite
def contexts(draw):
    price = draw(prices)
    atr = round(price * draw(st.floats(min_value=0.005, max_value=0.08)), 4)
    off = st.floats(min_value=0.2, max_value=6.0)
    support = tuple(sorted({round(price - draw(off) * atr, 2) for _ in range(draw(st.integers(0, 3)))}, reverse=True))
    resistance = tuple(sorted({round(price + draw(off) * atr, 2) for _ in range(draw(st.integers(0, 3)))}))
    return MarketContext(
        symbol="X",
        last_price=price,
        atr=atr,
        as_of=AS_OF,
        ema20=round(price + draw(st.floats(min_value=-2, max_value=2)) * atr, 2),
        support=support,
        resistance=resistance,
        swing_low=draw(st.none() | st.just(round(price - draw(off) * atr, 2))),
        swing_high=draw(st.none() | st.just(round(price + draw(off) * atr, 2))),
        consolidating=draw(st.booleans()),
        sigma_daily=draw(st.floats(min_value=0.005, max_value=0.05)),
        adv20=draw(st.none() | st.floats(min_value=1e3, max_value=1e8)),
        tick_size=TICK,
        confidence=draw(st.none() | st.floats(min_value=0, max_value=1)),
    )


params = st.builds(
    PlanParams,
    horizon=st.sampled_from(list(Horizon)),
    entry_strategy=st.none() | st.sampled_from(list(EntryStrategy)),
    stop_method=st.sampled_from(list(StopMethod)),
    percent_stop=st.floats(min_value=0.01, max_value=0.2),
    target_r_multiples=st.lists(st.floats(min_value=0.5, max_value=6), min_size=1, max_size=4).map(tuple),
    risk_profile=st.builds(
        RiskProfile,
        account_equity=st.floats(min_value=1e3, max_value=1e7),
        risk_per_trade_pct=st.floats(min_value=0.1, max_value=5),
        max_position_pct=st.floats(min_value=1, max_value=100),
        allow_short=st.booleans(),
    ),
    risk_modifier=st.floats(min_value=0.5, max_value=1.0),
)


def on_tick(x: float) -> bool:
    return (Decimal(str(x)) / Decimal(str(TICK))) % 1 == 0


@settings(max_examples=400, deadline=None)
@given(ctx=contexts(), p=params, direction=st.sampled_from(list(Direction)))
def test_plan_invariants(ctx, p, direction):
    try:
        plan = compute_trade_plan(direction, ctx, p, now=AS_OF)
    except PlanInputError:
        assume(False)  # inputs that cannot produce a plan are tested separately
        return
    s = 1 if direction is Direction.long else -1
    entry, stop = plan.entry.price, plan.stop.price

    # Stop is on the loss side, R > 0, every price is on the tick grid.
    assert s * (entry - stop) > 0
    assert plan.risk_reward.risk_per_share > 0
    assert all(on_tick(x) for x in [entry, stop, *(t.price for t in plan.targets)])

    # Targets are on the profit side, strictly ordered, fractions sum to 1.
    last = entry
    for t in plan.targets:
        assert s * (t.price - last) > 0
        assert t.r_multiple > 0
        last = t.price
    assert abs(sum(t.exit_fraction for t in plan.targets) - 1) < 1e-9

    # Sizing never exceeds any cap and the risk taken never exceeds the budget.
    ps, rp = plan.position_sizing, p.risk_profile
    assert ps.shares >= 0
    assert ps.shares * entry <= rp.account_equity * rp.max_position_pct / 100 + 1e-6
    assert ps.risk_amount <= rp.account_equity * rp.risk_per_trade_pct / 100 + 1e-6
    if ctx.adv20:
        assert ps.shares <= 0.01 * ctx.adv20

    # actionable is exactly "no blocking warning".
    assert plan.actionable == (not set(plan.warnings) & BLOCKING_WARNINGS)


@settings(max_examples=150, deadline=None)
@given(ctx=contexts(), p=params)
def test_short_mirrors_long(ctx, p):
    """Reflecting every price around a centre turns a long plan into the matching short plan."""
    centre = 1000.0  # a multiple of the tick; reflection maps tick-grid prices onto the grid

    def m(x):
        return None if x is None else round(2 * centre - x, 2)

    # Exact .5-tick ties round half-up on both sides, which breaks symmetry; keep zone edges off ties.
    assume(round(ctx.atr * 0.25 * 1000) % 5 != 0)
    mirrored = replace(
        ctx,
        last_price=m(ctx.last_price),
        ema20=m(ctx.ema20),
        support=tuple(m(x) for x in ctx.resistance),
        resistance=tuple(m(x) for x in ctx.support),
        swing_low=m(ctx.swing_high),
        swing_high=m(ctx.swing_low),
        sigma_daily=None,
    )
    ctx = replace(ctx, sigma_daily=None)
    p = replace(p, risk_profile=replace(p.risk_profile, allow_short=True))
    assume(p.stop_method is not StopMethod.volatility and p.stop_method is not StopMethod.percent)
    try:
        long_plan = compute_trade_plan(Direction.long, ctx, p, now=AS_OF)
        short_plan = compute_trade_plan(Direction.short, mirrored, p, now=AS_OF)
    except PlanInputError:
        assume(False)
        return
    # Zone midpoints can land on a half tick; compare entry within one tick and the rest exactly
    # when the entries agree.
    assume(abs(m(long_plan.entry.price) - short_plan.entry.price) < 1e-9)
    # A long target above 2·centre mirrors to a non-positive price, which the short plan drops.
    assume(all(t.price < 2 * centre for t in long_plan.targets))
    assert abs(m(long_plan.stop.price) - short_plan.stop.price) < 1e-9
    assert [round(m(t.price), 2) for t in long_plan.targets] == [t.price for t in short_plan.targets]
    assert long_plan.entry.type is short_plan.entry.type
