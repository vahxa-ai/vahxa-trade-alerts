from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from advisor.indicators import Bars

START = datetime(2024, 1, 1, tzinfo=UTC)


def make_bars(close, spread=0.01, volume=1_000_000.0, seed=0) -> Bars:
    """Daily bars around a close series; high/low a deterministic random spread around it."""
    close = np.asarray(close, float)
    rng = np.random.default_rng(seed)
    up = rng.uniform(0, spread, len(close))
    down = rng.uniform(0, spread, len(close))
    t = np.array([np.datetime64((START + timedelta(days=i)).replace(tzinfo=None), "us") for i in range(len(close))])
    return Bars(
        t=t,
        open=close.copy(),
        high=close * (1 + up),
        low=close * (1 - down),
        close=close,
        volume=np.full(len(close), volume) if np.isscalar(volume) else np.asarray(volume, float),
    )


@pytest.fixture
def random_walk() -> Bars:
    rng = np.random.default_rng(7)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.015, 600)))
    return make_bars(close, spread=0.02, volume=rng.uniform(1e5, 1e6, 600), seed=7)
