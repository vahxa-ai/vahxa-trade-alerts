"""Load the trade-plan engine's market context from stored data."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncConnection

from advisor.calendars import calendar_for
from advisor.common.problems import ProblemError
from advisor.indicators.context import market_context
from advisor.marketdata.repository import BarRepository
from advisor.tradeplan.models import MarketContext

# Enough daily bars for EMA200 plus the 250-bar level lookback.
CONTEXT_BARS = 300


async def load_market_context(
    conn: AsyncConnection,
    symbol: str,
    *,
    last_price: float | None = None,
    **context_kwargs,
) -> MarketContext:
    """Instrument tick size + the latest daily bars (as traded, not dividend-adjusted) → context.

    The calendar comes from the instrument's exchange and asset class. Raises a 404 problem for an
    unknown instrument and ``InsufficientHistory`` when there are too few bars (the API maps that
    to 422).
    """
    repo = BarRepository(conn)
    inst = await repo.get_instrument(symbol)
    if inst is None:
        raise ProblemError(404, f"Unknown instrument {symbol}")
    stored = await repo.get_bars(symbol, "1d", limit=CONTEXT_BARS, latest=True, adjusted=False)
    return market_context(
        symbol,
        stored.bars,
        last_price=last_price,
        tick_size=inst.tick_size,
        calendar=calendar_for(inst.exchange, inst.asset_class),
        **context_kwargs,
    )
