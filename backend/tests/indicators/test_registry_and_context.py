import numpy as np
import pytest

from advisor.indicators import Bars, InsufficientHistory, UnknownIndicator, classify_trend, compute, market_context
from advisor.tradeplan import Direction, PlanParams, RiskProfile, Trend, compute_trade_plan

from .conftest import make_bars

# ---------------------------------------------------------------- registry


def test_compute_named_series(random_walk):
    out = compute(random_walk, ["ema_20", "sma_50", "rsi_14", "atr_14", "adx_14", "macd", "obv", "ema_20"])
    assert set(out) == {
        "ema_20", "sma_50", "rsi_14", "atr_14", "adx_14", "plus_di_14", "minus_di_14",
        "macd.line", "macd.signal", "macd.hist", "obv",
    }
    assert all(len(v) == len(random_walk) for v in out.values())


@pytest.mark.parametrize("name", ["foo", "ema_1", "ema_401", "rsi", "ema_20x", "EMA_20"])
def test_unknown_names_rejected_before_computing(random_walk, name):
    with pytest.raises(UnknownIndicator):
        compute(random_walk, ["ema_20", name])


def test_short_history_gives_nan_series():
    out = compute(make_bars(np.linspace(10, 12, 30)), ["sma_200", "adx_20", "macd", "ema_10"])
    assert np.isnan(out["sma_200"]).all() and np.isnan(out["plus_di_20"]).all()
    assert np.isnan(out["macd.hist"]).all()
    assert not np.isnan(out["ema_10"][-1])


# ---------------------------------------------------------------- trend


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ((105, 100, 95, 90, 30), Trend.up),
        ((85, 90, 95, 100, 30), Trend.down),
        ((100, 100, 95, 90, 15), Trend.range),
        ((97, 100, 95, 90, 30), None),  # strong ADX, price under EMA20: mixed
        ((105, 100, 95, None, 30), Trend.up),  # no EMA200 yet
        ((105, 100, None, None, 30), None),
    ],
)
def test_classify_trend(args, expected):
    assert classify_trend(*args) is expected


# ---------------------------------------------------------------- market context → engine


def _uptrend_with_pullbacks(n=260, seed=3):
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    return 50 * np.exp(0.002 * t) * (1 + 0.04 * np.sin(t / 6)) * (1 + rng.normal(0, 0.003, n))


def test_context_from_bars_feeds_the_engine():
    bars = make_bars(_uptrend_with_pullbacks(), spread=0.01)
    ctx = market_context("TEST", bars, confidence=0.7)
    assert ctx.atr > 0 and ctx.ema20 is not None
    assert ctx.adv20 == pytest.approx(1_000_000)
    assert ctx.sigma_daily > 0
    assert ctx.as_of.tzinfo is not None
    assert all(s < ctx.last_price for s in ctx.support)
    assert all(r > ctx.last_price for r in ctx.resistance)
    assert ctx.swing_low is not None and ctx.swing_high is not None

    plan = compute_trade_plan(
        Direction.long, ctx, PlanParams(risk_profile=RiskProfile(account_equity=100_000)), now=ctx.as_of
    )
    assert plan.stop.price < plan.entry.price < plan.targets[0].price
    assert plan.position_sizing.shares > 0


def test_context_detects_trends():
    up = market_context("UP", make_bars(100 * np.exp(np.linspace(0, 0.8, 250))))
    down = market_context("DN", make_bars(100 * np.exp(np.linspace(0, -0.8, 250))))
    assert up.trend is Trend.up
    assert down.trend is Trend.down


def _bars_from_close(close, half_range):
    close = np.asarray(close, float)
    t = np.arange("2024-01-01", len(close), dtype="datetime64[D]").astype("datetime64[us]")
    return Bars(t, close, close + half_range, close - half_range, close, np.full(len(close), 1e6))


def test_context_flags_consolidation_near_a_level():
    # Rally to 101 (swing high → resistance ~101.3), pullback to 97, then a tight base just under it.
    close = np.concatenate([
        np.linspace(80, 101, 40),
        np.linspace(100.5, 97, 8),
        np.linspace(97.5, 100.5, 6),
        np.tile([100.7, 100.9], 6),
    ])
    ctx = market_context("BOX", _bars_from_close(close, 0.3))
    last10 = close[-10:]
    assert (last10.max() + 0.3) - (last10.min() - 0.3) <= 2 * ctx.atr  # tight
    assert any(abs(r - ctx.last_price) <= ctx.atr for r in ctx.resistance)  # under resistance
    assert ctx.consolidating

    # Equally tight, but after a straight rise there are no swing points, so no level is nearby.
    no_levels = np.concatenate([np.linspace(60, 100.5, 50), np.tile([100.7, 100.9], 6)])
    ctx = market_context("FAR", _bars_from_close(no_levels, 0.3))
    assert ctx.support == () and ctx.resistance == ()
    assert not ctx.consolidating


def test_context_needs_history():
    with pytest.raises(InsufficientHistory):
        market_context("NEW", make_bars(np.linspace(10, 11, 29)))


def test_live_price_overrides_last_close():
    bars = make_bars(_uptrend_with_pullbacks())
    assert market_context("X", bars, last_price=123.45).last_price == 123.45
