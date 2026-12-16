from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from advisor.indicators import Bars, InsufficientHistory
from advisor.indicators import core as C


def _talib():
    """TA-Lib is a test-only reference; without it only the TA-Lib comparisons are skipped."""
    return pytest.importorskip("talib")


# ---------------------------------------------------------------- against TA-Lib


@pytest.mark.parametrize("seed", [1, 7, 42])
def test_exact_matches_with_talib(seed):
    talib = _talib()
    rng = np.random.default_rng(seed)
    n = 400
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    h, lo, v = c * (1 + rng.uniform(0, 0.02, n)), c * (1 - rng.uniform(0, 0.02, n)), rng.uniform(1e5, 1e6, n)
    pairs = {
        "sma_20": (C.sma(c, 20), talib.SMA(c, 20)),
        "ema_20": (C.ema(c, 20), talib.EMA(c, 20)),
        "ema_200": (C.ema(c, 200), talib.EMA(c, 200)),
        "rsi_14": (C.rsi(c, 14), talib.RSI(c, 14)),
        "atr_14": (C.atr(h, lo, c, 14), talib.ATR(h, lo, c, 14)),
        "obv": (C.obv(c, v), talib.OBV(c, v)),
    }
    for name, (ours, ref) in pairs.items():
        # Same warm-up (NaN in the same places) and the same values.
        np.testing.assert_array_equal(np.isnan(ours), np.isnan(ref), err_msg=name)
        np.testing.assert_allclose(ours, ref, rtol=1e-10, atol=1e-9, equal_nan=True, err_msg=name)


@pytest.mark.parametrize("seed", [1, 7, 42])
def test_adx_and_macd_converge_to_talib(seed):
    """ADX (Wilder's original seeding) and MACD (fast EMA seeded on its own) differ from TA-Lib during
    warm-up only; after a few hundred bars they agree to high precision."""
    talib = _talib()
    rng = np.random.default_rng(seed)
    n = 600
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    h, lo = c * (1 + rng.uniform(0, 0.02, n)), c * (1 - rng.uniform(0, 0.02, n))
    a = C.adx(h, lo, c, 14)
    m = C.macd(c)
    ref_line, ref_sig, ref_hist = talib.MACD(c)
    tail = slice(-300, None)
    np.testing.assert_allclose(a["adx"][tail], talib.ADX(h, lo, c, 14)[tail], atol=1e-6)
    np.testing.assert_allclose(a["plus_di"][tail], talib.PLUS_DI(h, lo, c, 14)[tail], atol=1e-6)
    np.testing.assert_allclose(a["minus_di"][tail], talib.MINUS_DI(h, lo, c, 14)[tail], atol=1e-6)
    np.testing.assert_allclose(m["line"][tail], ref_line[tail], atol=1e-9)
    np.testing.assert_allclose(m["signal"][tail], ref_sig[tail], atol=1e-9)
    np.testing.assert_allclose(m["hist"][tail], ref_hist[tail], atol=1e-9)
    assert np.argmax(~np.isnan(a["adx"])) == 27  # starts at 2n−1, like TA-Lib


# ---------------------------------------------------------------- by hand


def test_sma_ema_small_cases():
    x = np.array([1.0, 2, 3, 4, 5])
    np.testing.assert_allclose(C.sma(x, 3), [np.nan, np.nan, 2, 3, 4])
    # EMA(3): α = 0.5, seed = mean(1,2,3) = 2 → 3 → 4
    np.testing.assert_allclose(C.ema(x, 3), [np.nan, np.nan, 2, 3, 4])


def test_rsi_extremes():
    assert C.rsi(np.arange(1.0, 31.0), 14)[-1] == 100.0  # only gains
    assert C.rsi(np.arange(30.0, 0.0, -1), 14)[-1] == 0.0  # only losses
    assert C.rsi(np.full(30, 5.0), 14)[-1] == 50.0  # no movement


def test_true_range_uses_previous_close():
    h, lo, c = np.array([10.0, 11, 12]), np.array([9.0, 10, 11.5]), np.array([9.5, 10.5, 11.8])
    np.testing.assert_allclose(C.true_range(h, lo, c), [np.nan, 1.5, 1.5])  # gaps count: 12 − 10.5


def test_obv():
    np.testing.assert_allclose(C.obv(np.array([1.0, 2, 2, 1]), np.array([10.0, 20, 30, 40])), [10, 30, 30, -10])


def test_log_return_std():
    c = 100 * np.exp(np.cumsum(np.tile([0.01, -0.01], 15)))
    s = C.log_return_std(c, 20)
    assert np.isnan(s[19]) and not np.isnan(s[20])
    assert s[-1] == pytest.approx(np.std(np.tile([0.01, -0.01], 10), ddof=1))


def test_insufficient_history_and_bad_periods():
    with pytest.raises(InsufficientHistory):
        C.sma(np.arange(5.0), 10)
    with pytest.raises(InsufficientHistory):
        C.atr(np.ones(14), np.ones(14), np.ones(14), 14)  # needs 15
    with pytest.raises(InsufficientHistory):
        C.adx(np.ones(27), np.ones(27), np.ones(27), 14)  # needs 28
    with pytest.raises(ValueError):
        C.sma(np.arange(5.0), 0)
    with pytest.raises(ValueError):
        C.macd(np.arange(100.0), fast=26, slow=12)


# ---------------------------------------------------------------- Bars


def test_bars_validation():
    t = np.array(["2026-01-01", "2026-01-02"], dtype="datetime64[us]")
    ok = np.array([1.0, 2.0])
    with pytest.raises(ValueError, match="ascending"):
        Bars(t[::-1], ok, ok, ok, ok, ok)
    with pytest.raises(ValueError, match="high < low"):
        Bars(t, ok, np.array([1.0, 1.0]), np.array([1.0, 2.0]), ok, ok)
    with pytest.raises(ValueError, match="expected 2"):
        Bars(t, ok, ok, ok, ok, np.array([1.0]))


def test_bars_from_records_normalizes_to_utc():
    est = timezone(timedelta(hours=-5))
    rows = [
        {"t": "2026-12-14T21:00:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100},
        {"t": datetime(2026, 12, 15, 16, 0, tzinfo=est), "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100},
    ]
    b = Bars.from_records(rows)
    assert str(b.t[0]) == "2026-12-14T21:00:00.000000"
    assert str(b.t[1]) == "2026-12-15T21:00:00.000000"  # 16:00 EST = 21:00 UTC
