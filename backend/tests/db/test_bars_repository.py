from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from sqlalchemy import text

from advisor.common.problems import ProblemError
from advisor.indicators import InsufficientHistory
from advisor.marketdata.context import load_market_context
from advisor.marketdata.repository import BarRepository, BarRow
from advisor.tradeplan import Direction, PlanParams, RiskProfile, compute_trade_plan

pytestmark = pytest.mark.anyio

T0 = datetime(2026, 1, 2, 21, tzinfo=UTC)


def bar(i, close, adj=None, spread=0.01, volume=1e6):
    return BarRow(T0 + timedelta(days=i), close, close * (1 + spread), close * (1 - spread), close, volume, adj)


async def add_instrument(conn, symbol="TEST", tick=0.01, exchange=None):
    await conn.execute(
        text("INSERT INTO instrument (symbol, asset_class, tick_size, exchange) VALUES (:s, 'equity', :t, :e)"),
        {"s": symbol, "t": tick, "e": exchange},
    )


async def test_upsert_counts_inserted_updated_unchanged(conn):
    repo = BarRepository(conn)
    rows = [bar(i, 100 + i) for i in range(5)]
    assert await repo.upsert_bars("TEST", "1d", "polygon", rows) == (5, 0, 0)
    # Same data again: nothing changes.
    assert await repo.upsert_bars("TEST", "1d", "polygon", rows) == (0, 0, 5)
    # One corrected bar and one new bar.
    changed = [*rows[:4], bar(4, 104.5), bar(5, 106)]
    assert await repo.upsert_bars("TEST", "1d", "polygon", changed) == (1, 1, 4)
    stored = await repo.get_bars("TEST", "1d", adjusted=False)
    assert len(stored.bars) == 6
    assert stored.bars.close[4] == pytest.approx(104.5)


async def test_get_bars_range_limit_and_latest(conn):
    repo = BarRepository(conn)
    await repo.upsert_bars("TEST", "1d", "polygon", [bar(i, 100 + i) for i in range(10)])
    await repo.upsert_bars("TEST", "1h", "polygon", [bar(0, 1)])  # other interval is not mixed in

    first3 = await repo.get_bars("TEST", "1d", limit=3, adjusted=False)
    np.testing.assert_allclose(first3.bars.close, [100, 101, 102])
    last3 = await repo.get_bars("TEST", "1d", limit=3, latest=True, adjusted=False)
    np.testing.assert_allclose(last3.bars.close, [107, 108, 109])  # still ascending
    ranged = await repo.get_bars("TEST", "1d", start=T0 + timedelta(days=2), end=T0 + timedelta(days=4),
                                 adjusted=False)
    np.testing.assert_allclose(ranged.bars.close, [102, 103, 104])  # both ends inclusive
    assert ranged.sources == ("polygon",)
    assert len((await repo.get_bars("NOPE", "1d")).bars) == 0


async def test_adjusted_read_scales_by_adj_close(conn):
    repo = BarRepository(conn)
    await repo.upsert_bars("TEST", "1d", "polygon", [bar(0, 100, adj=95), bar(1, 101)])
    adj = await repo.get_bars("TEST", "1d", adjusted=True)
    raw = await repo.get_bars("TEST", "1d", adjusted=False)
    assert adj.bars.close[0] == pytest.approx(95) and raw.bars.close[0] == pytest.approx(100)
    assert adj.bars.high[0] == pytest.approx(101 * 0.95)
    assert adj.bars.close[1] == pytest.approx(101)


async def test_sources_ordered_by_frequency(conn):
    repo = BarRepository(conn)
    await repo.upsert_bars("TEST", "1d", "tiingo", [bar(i, 100) for i in range(3)])
    await repo.upsert_bars("TEST", "1d", "polygon", [bar(i, 100) for i in range(3, 4)])
    assert (await repo.get_bars("TEST", "1d")).sources == ("tiingo", "polygon")


async def test_large_upsert_is_batched(conn):
    repo = BarRepository(conn)
    rows = [bar(i, 50 + (i % 30)) for i in range(2_500)]
    assert (await repo.upsert_bars("TEST", "1d", "polygon", rows)).inserted == 2_500


async def test_invalid_interval_and_rows(conn):
    repo = BarRepository(conn)
    with pytest.raises(ValueError, match="interval"):
        await repo.get_bars("TEST", "2d")
    with pytest.raises(ValueError, match="high"):
        await repo.upsert_bars("TEST", "1d", "x", [BarRow(T0, 1, 1, 2, 1, 10)])


async def test_instrument_lookup(conn):
    await add_instrument(conn, "TEST", 0.05, exchange="NASDAQ")
    repo = BarRepository(conn)
    inst = await repo.get_instrument("TEST")
    assert (inst.symbol, inst.tick_size, inst.active) == ("TEST", 0.05, True)
    assert (inst.exchange, inst.asset_class) == ("NASDAQ", "equity")
    assert await repo.get_instrument("NOPE") is None


async def test_context_from_stored_bars_to_plan(conn):
    await add_instrument(conn, exchange="XNYS")
    t = np.arange(300)
    closes = 50 * np.exp(0.002 * t) * (1 + 0.04 * np.sin(t / 6))
    await BarRepository(conn).upsert_bars("TEST", "1d", "polygon", [bar(i, round(c, 2)) for i, c in enumerate(closes)])

    ctx = await load_market_context(conn, "TEST", confidence=0.7)
    assert ctx.tick_size == 0.01
    assert ctx.calendar.code == "XNYS"
    assert ctx.last_price == pytest.approx(round(closes[-1], 2))
    assert ctx.as_of == T0 + timedelta(days=299)

    plan = compute_trade_plan(Direction.long, ctx, PlanParams(risk_profile=RiskProfile(account_equity=100_000)),
                              now=ctx.as_of)
    assert plan.stop.price < plan.entry.price < plan.targets[0].price


async def test_context_errors(conn):
    with pytest.raises(ProblemError) as exc:
        await load_market_context(conn, "NOPE")
    assert exc.value.status == 404

    await add_instrument(conn, "NEW")
    await BarRepository(conn).upsert_bars("NEW", "1d", "polygon", [bar(i, 10) for i in range(20)])
    with pytest.raises(InsufficientHistory):
        await load_market_context(conn, "NEW")
