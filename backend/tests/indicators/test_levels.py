import numpy as np
import pytest

from advisor.indicators import support_resistance, swing_points
from advisor.indicators.levels import last_swing

from .conftest import make_bars


def test_swing_points_on_a_zigzag():
    high = np.array([1, 2, 3, 4, 3, 2, 1, 2, 3, 2, 1, 0.5, 1, 2], float)
    low = high - 0.5
    pts = swing_points(high, low, strength=2)
    assert [(p.index, p.kind) for p in pts] == [(3, "high"), (6, "low"), (8, "high"), (11, "low")]
    assert last_swing(pts, "low").price == 0.0


def test_flat_top_gives_one_pivot_on_its_last_bar():
    high = np.array([1, 2, 3, 3, 2, 1], float)
    pts = [p for p in swing_points(high, high - 1, strength=2) if p.kind == "high"]
    assert [p.index for p in pts] == [3]


def test_unconfirmed_pivot_at_the_end_is_ignored():
    high = np.array([1, 2, 3, 4, 5], float)
    assert [p for p in swing_points(high, high - 1, strength=2) if p.kind == "high"] == []


def _oscillate(n_cycles, lows, highs, steps=6):
    """Close series bouncing between the given lows and highs, one pair per cycle."""
    out = []
    for lo, hi in zip(lows[:n_cycles], highs[:n_cycles], strict=True):
        out += list(np.linspace(lo, hi, steps)) + list(np.linspace(hi, lo, steps))[1:-1]
    return np.array(out)


def test_levels_cluster_and_order_by_strength():
    # Bounces off ~90 four times and ~80 once; tops at ~110 three times and ~120 once. Ends near 100.
    lows = [90, 90.3, 80, 89.8, 90.1]
    highs = [110, 110.4, 120, 109.7, 105]
    lead_in = np.linspace(100, 91, 4)  # so the first low has bars on its left and can be a pivot
    close = np.concatenate([lead_in, _oscillate(5, lows, highs), np.linspace(90.1, 100, 4)])
    bars = make_bars(close, spread=0.0001)
    lv = support_resistance(bars, atr=2.0, strength=2)

    assert lv.support[0].price == pytest.approx(90.05, abs=0.2)
    assert lv.support[0].touches == 4
    assert lv.support[0].strength == 1.0  # strongest level overall
    assert {round(s.price) for s in lv.support} >= {90, 80}
    assert lv.resistance[0].price == pytest.approx(110, abs=0.5)
    assert lv.resistance[0].touches == 3
    assert all(s.price < 100 for s in lv.support) and all(r.price > 100 for r in lv.resistance)
    strengths = [lvl.strength for lvl in lv.resistance]
    assert strengths == sorted(strengths, reverse=True)


def test_cluster_width_never_exceeds_tolerance():
    # Pivot highs every 0.8 apart: with tolerance 1.0 they must not chain into one level.
    highs = [100, 100.8, 101.6, 102.4, 103.2]
    close = np.append(_oscillate(5, [90] * 5, highs), [95])
    lv = support_resistance(make_bars(close, spread=0.0001), atr=2.0, strength=2, tolerance_atr=0.5)
    assert len(lv.resistance) >= 3


def test_recent_touches_weigh_more():
    # Same number of touches; the recent level must rank first.
    close = np.append(_oscillate(4, [90, 90, 80, 80], [110] * 4), [100])
    lv = support_resistance(make_bars(close, spread=0.0001), atr=2.0, strength=2, half_life=10)
    assert round(lv.support[0].price) == 80


def test_no_pivots_gives_no_levels():
    lv = support_resistance(make_bars(np.linspace(50, 100, 60), spread=0.0), atr=1.0, strength=2)
    assert lv.support == () and lv.resistance == ()
