"""Market data read from stored bars: ``getBars`` and ``getIndicatorSeries``."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Annotated

import numpy as np
from fastapi import APIRouter, Depends, Path, Query
from pydantic import AwareDatetime
from sqlalchemy.ext.asyncio import AsyncConnection

from advisor.api.auth import require
from advisor.common.problems import ProblemError
from advisor.contracts import rest
from advisor.db.engine import connection
from advisor.indicators.bars import Bars
from advisor.indicators.registry import UnknownIndicator, compute, resolve
from advisor.marketdata.repository import BarRepository

router = APIRouter(tags=["Market Data"], dependencies=[Depends(require(rest.Role.viewer))])

SYMBOL_PATTERN = r"^[A-Za-z0-9.\-^=:]{1,20}$"
Symbol = Annotated[str, Path(pattern=SYMBOL_PATTERN)]
From = Annotated[AwareDatetime | None, Query(alias="from")]
To = Annotated[AwareDatetime | None, Query()]

INDICATOR_DEFAULT_POINTS = 500
INDICATOR_MAX_POINTS = 5_000
INDICATOR_WARMUP_BARS = 400
MAX_INDICATORS = 12


def normalize_symbol(symbol: str) -> str:
    return symbol.upper()


def _check_range(start: datetime | None, end: datetime | None) -> None:
    if start is not None and end is not None and start > end:
        raise ProblemError(400, "`from` must not be after `to`", errors=[{"field": "from", "message": "after `to`"}])


async def _require_instrument(repo: BarRepository, symbol: str) -> None:
    if await repo.get_instrument(symbol) is None:
        raise ProblemError(404, f"Unknown instrument {symbol}")


def _times(bars: Bars) -> list[datetime]:
    return [t.replace(tzinfo=UTC) for t in bars.t.astype("datetime64[us]").astype(datetime)]


def _num(x: float) -> float | None:
    return None if math.isnan(x) else round(float(x), 6)


@router.get(
    "/v1/market-data/{symbol}/bars",
    operation_id="getBars",
    response_model=rest.BarSeries,
    response_model_exclude_none=True,
)
async def get_bars(
    symbol: Symbol,
    interval: rest.BarInterval,
    from_: From = None,
    to: To = None,
    adjusted: bool = True,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    conn: AsyncConnection = Depends(connection),
) -> rest.BarSeries:
    symbol = normalize_symbol(symbol)
    _check_range(from_, to)
    repo = BarRepository(conn)
    await _require_instrument(repo, symbol)
    stored = await repo.get_bars(
        symbol, interval.value, start=from_, end=to, limit=limit, latest=from_ is None, adjusted=adjusted
    )
    b = stored.bars
    source = next((s for s in stored.sources if s in rest.ProviderType._value2member_map_), None)
    return rest.BarSeries(
        symbol=symbol,
        interval=interval,
        adjusted=adjusted,
        source=source,
        bars=[
            rest.Bar(t=t, o=_num(o), h=_num(h), l=_num(lo), c=_num(c), v=float(v))
            for t, o, h, lo, c, v in zip(_times(b), b.open, b.high, b.low, b.close, b.volume, strict=True)
        ],
    )


def _concat(a: Bars, b: Bars) -> Bars:
    fields = ("t", "open", "high", "low", "close", "volume")
    return Bars(*(np.concatenate([getattr(a, f), getattr(b, f)]) for f in fields))


def _indicator_names(raw: list[str]) -> list[str]:
    names = list(dict.fromkeys(n.strip() for item in raw for n in item.split(",") if n.strip()))
    if not names:
        raise ProblemError(400, "No indicator names given", errors=[{"field": "names", "message": "required"}])
    if len(names) > MAX_INDICATORS:
        raise ProblemError(
            400, f"At most {MAX_INDICATORS} indicators", errors=[{"field": "names", "message": "too many"}]
        )
    for n in names:
        try:
            resolve(n)
        except UnknownIndicator as e:
            raise ProblemError(400, str(e), errors=[{"field": "names", "message": str(e)}]) from e
    return names


@router.get(
    "/v1/market-data/{symbol}/indicators",
    operation_id="getIndicatorSeries",
    response_model=rest.IndicatorSeries,
)
async def get_indicator_series(
    symbol: Symbol,
    interval: rest.BarInterval,
    names: Annotated[list[str], Query()],
    from_: From = None,
    to: To = None,
    conn: AsyncConnection = Depends(connection),
) -> rest.IndicatorSeries:
    symbol = normalize_symbol(symbol)
    wanted = _indicator_names(names)
    _check_range(from_, to)
    repo = BarRepository(conn)
    await _require_instrument(repo, symbol)

    if from_ is not None:
        main = await repo.get_bars(symbol, interval.value, start=from_, end=to, limit=INDICATOR_MAX_POINTS)
    else:
        main = await repo.get_bars(symbol, interval.value, end=to, limit=INDICATOR_DEFAULT_POINTS, latest=True)
    bars = main.bars
    warm = 0
    if len(bars):
        first = _times(bars)[0]
        before = await repo.get_bars(
            symbol, interval.value, end=first - timedelta(microseconds=1), limit=INDICATOR_WARMUP_BARS, latest=True
        )
        warm = len(before.bars)
        bars = _concat(before.bars, bars) if warm else bars

    values = compute(bars, wanted)
    times = _times(main.bars)
    return rest.IndicatorSeries(
        symbol=symbol,
        interval=interval,
        series={
            key: [rest.Series(t=t, v=_num(v)) for t, v in zip(times, arr[warm:], strict=True)]
            for key, arr in values.items()
        },
    )
