"""Stored price bars (``price_bar``) and instrument reference data.

Price convention: OHLC and volume are stored split-adjusted; ``adj_close`` is additionally
dividend-adjusted. Reading with ``adjusted=True`` scales OHLC by ``adj_close / close`` (volume is
unchanged, dividends do not affect it). Reading with ``adjusted=False`` returns prices as traded
(after splits), which is what trade plans and live quotes use.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import NamedTuple

import numpy as np
from sqlalchemy import func, literal_column, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from advisor.db.tables import instrument, price_bar
from advisor.indicators.bars import Bars

INTERVALS = frozenset({"1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w", "1mo"})
MAX_READ = 10_000
UPSERT_BATCH = 1_000
_VALUE_COLS = ("open", "high", "low", "close", "adj_close", "volume", "vwap", "source")


@dataclass(frozen=True)
class InstrumentRef:
    symbol: str
    tick_size: float
    currency: str | None
    active: bool
    exchange: str | None = None
    asset_class: str | None = None


@dataclass(frozen=True)
class BarRow:
    """One bar to store. ``t`` is the bar's open time and must be timezone-aware."""

    t: datetime
    open: float | Decimal
    high: float | Decimal
    low: float | Decimal
    close: float | Decimal
    volume: float | Decimal
    adj_close: float | Decimal | None = None
    vwap: float | Decimal | None = None


@dataclass(frozen=True)
class StoredBars:
    symbol: str
    interval: str
    adjusted: bool
    bars: Bars
    sources: tuple[str, ...]  # providers the bars came from, most frequent first


class UpsertResult(NamedTuple):
    inserted: int
    updated: int
    unchanged: int


def _check_interval(interval: str) -> None:
    if interval not in INTERVALS:
        raise ValueError(f"unknown interval {interval!r}")


def rows_to_bars(rows: Sequence[Sequence], adjusted: bool) -> Bars:
    """Rows of (ts, open, high, low, close, adj_close, volume) in time order → ``Bars``."""
    if not rows:
        empty = np.array([], dtype=float)
        return Bars(np.array([], dtype="datetime64[us]"), empty, empty, empty, empty, empty)
    t = np.array([r[0].astimezone(UTC).replace(tzinfo=None) for r in rows], dtype="datetime64[us]")
    o, h, lo, c = (np.array([float(r[i]) for r in rows]) for i in (1, 2, 3, 4))
    v = np.array([float(r[6]) for r in rows])
    if adjusted:
        adj = np.array([float(r[5]) if r[5] is not None else np.nan for r in rows])
        factor = np.where(np.isnan(adj) | (c == 0), 1.0, adj / np.where(c == 0, 1.0, c))
        o, h, lo, c = o * factor, h * factor, lo * factor, c * factor
    return Bars(t, o, h, lo, c, v)


def _validate(row: BarRow) -> None:
    if row.t.tzinfo is None:
        raise ValueError(f"bar time {row.t} has no time zone")
    if not row.high >= row.low:
        raise ValueError(f"bar {row.t}: high {row.high} < low {row.low}")
    if min(row.open, row.high, row.low, row.close) <= 0:
        raise ValueError(f"bar {row.t}: prices must be positive")
    if row.volume < 0:
        raise ValueError(f"bar {row.t}: negative volume")


class BarRepository:
    """Queries run on the caller's connection and transaction; nothing here commits."""

    def __init__(self, conn: AsyncConnection) -> None:
        self.conn = conn

    async def get_instrument(self, symbol: str) -> InstrumentRef | None:
        i = instrument.c
        q = select(i.symbol, i.tick_size, i.currency, i.active, i.exchange, i.asset_class).where(i.symbol == symbol)
        row = (await self.conn.execute(q)).first()
        if row is None:
            return None
        return InstrumentRef(
            row.symbol, float(row.tick_size), row.currency, row.active, row.exchange, row.asset_class
        )

    async def get_bars(
        self,
        symbol: str,
        interval: str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int | None = None,
        latest: bool = False,
        adjusted: bool = True,
    ) -> StoredBars:
        """Bars in ascending time order, ``start <= ts <= end``.

        With ``latest=True`` the *last* ``limit`` bars of the range are returned (still in ascending
        order); otherwise the first ``limit``.
        """
        _check_interval(interval)
        n = min(limit or MAX_READ, MAX_READ)
        pb = price_bar.c
        q = select(pb.ts, pb.open, pb.high, pb.low, pb.close, pb.adj_close, pb.volume, pb.source).where(
            pb.symbol == symbol, pb.interval == interval
        )
        if start is not None:
            q = q.where(pb.ts >= start)
        if end is not None:
            q = q.where(pb.ts <= end)
        q = q.order_by(pb.ts.desc() if latest else pb.ts.asc()).limit(n)
        rows = (await self.conn.execute(q)).all()
        if latest:
            rows.reverse()
        counts: dict[str, int] = {}
        for r in rows:
            counts[r.source] = counts.get(r.source, 0) + 1
        sources = tuple(sorted(counts, key=lambda s: (-counts[s], s)))
        return StoredBars(symbol, interval, adjusted, rows_to_bars(rows, adjusted), sources)

    async def upsert_bars(self, symbol: str, interval: str, source: str, rows: Sequence[BarRow]) -> UpsertResult:
        """Insert or update bars on (symbol, interval, ts). Rows whose values did not change are left
        alone, so re-ingesting the same data is cheap and reported as ``unchanged``."""
        _check_interval(interval)
        for r in rows:
            _validate(r)
        inserted = updated = 0
        for i in range(0, len(rows), UPSERT_BATCH):
            batch = rows[i : i + UPSERT_BATCH]
            stmt = insert(price_bar).values(
                [
                    {
                        "symbol": symbol,
                        "interval": interval,
                        "ts": r.t,
                        "open": r.open,
                        "high": r.high,
                        "low": r.low,
                        "close": r.close,
                        "adj_close": r.adj_close,
                        "volume": r.volume,
                        "vwap": r.vwap,
                        "source": source,
                    }
                    for r in batch
                ]
            )
            current = tuple_(*(price_bar.c[c] for c in _VALUE_COLS))
            incoming = tuple_(*(stmt.excluded[c] for c in _VALUE_COLS))
            stmt = stmt.on_conflict_do_update(
                index_elements=[price_bar.c.symbol, price_bar.c.interval, price_bar.c.ts],
                set_={**{c: stmt.excluded[c] for c in _VALUE_COLS}, "ingested_at": func.now()},
                where=current.is_distinct_from(incoming),
            ).returning(literal_column("(xmax = 0)").label("inserted"))
            for (was_insert,) in (await self.conn.execute(stmt)).all():
                if was_insert:
                    inserted += 1
                else:
                    updated += 1
        return UpsertResult(inserted, updated, len(rows) - inserted - updated)
