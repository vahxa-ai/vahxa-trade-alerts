from datetime import UTC, datetime

import pytest

from advisor.tradeplan import MarketContext, Trend

AS_OF = datetime(2026, 12, 15, 21, 0, tzinfo=UTC)  # a Tuesday, after the close


@pytest.fixture
def example_ctx() -> MarketContext:
    """ARCHITECTURE.md §5.5 worked example inputs."""
    return MarketContext(
        symbol="NVDA",
        last_price=100.0,
        atr=2.5,
        ema20=98.0,
        as_of=AS_OF,
        support=(96.0, 91.2),
        resistance=(104.0, 105.5),
        swing_low=95.8,
        swing_high=103.9,
        trend=Trend.up,
        win_probability=0.55,
    )
