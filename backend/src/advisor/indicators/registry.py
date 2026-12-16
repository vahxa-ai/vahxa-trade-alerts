"""Named indicator series, as requested by ``GET /v1/market-data/{symbol}/indicators?names=``.

Names: ``sma_<n>``, ``ema_<n>``, ``rsi_<n>``, ``atr_<n>``, ``adx_<n>`` (also gives ``plus_di_<n>``
and ``minus_di_<n>``), ``macd`` (``macd.line``, ``macd.signal``, ``macd.hist``; 12/26/9) and ``obv``.
The same names are used as ``indicator_value.name`` in the cache table.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

import numpy as np

from advisor.indicators import core
from advisor.indicators.bars import Bars, InsufficientHistory

MIN_PERIOD, MAX_PERIOD = 2, 400
_PERIODIC = re.compile(r"^(sma|ema|rsi|atr|adx)_(\d{1,3})$")


class UnknownIndicator(ValueError):
    """The name is not a supported indicator (the API answers 400)."""


def _periodic(kind: str, n: int) -> Callable[[Bars], dict[str, np.ndarray]]:
    def f(b: Bars) -> dict[str, np.ndarray]:
        if kind == "sma":
            return {f"sma_{n}": core.sma(b.close, n)}
        if kind == "ema":
            return {f"ema_{n}": core.ema(b.close, n)}
        if kind == "rsi":
            return {f"rsi_{n}": core.rsi(b.close, n)}
        if kind == "atr":
            return {f"atr_{n}": core.atr(b.high, b.low, b.close, n)}
        r = core.adx(b.high, b.low, b.close, n)
        return {f"adx_{n}": r["adx"], f"plus_di_{n}": r["plus_di"], f"minus_di_{n}": r["minus_di"]}

    return f


def _macd(b: Bars) -> dict[str, np.ndarray]:
    return {f"macd.{k}": v for k, v in core.macd(b.close).items()}


def _obv(b: Bars) -> dict[str, np.ndarray]:
    return {"obv": core.obv(b.close, b.volume)}


def resolve(name: str) -> Callable[[Bars], dict[str, np.ndarray]]:
    if name == "macd":
        return _macd
    if name == "obv":
        return _obv
    m = _PERIODIC.match(name)
    if not m:
        raise UnknownIndicator(f"unknown indicator {name!r}")
    n = int(m.group(2))
    if not MIN_PERIOD <= n <= MAX_PERIOD:
        raise UnknownIndicator(f"{name}: period must be between {MIN_PERIOD} and {MAX_PERIOD}")
    return _periodic(m.group(1), n)


def compute(bars: Bars, names: Iterable[str]) -> dict[str, np.ndarray]:
    """Compute every requested series. A series without enough history comes back all NaN."""
    fns = [(name, resolve(name)) for name in dict.fromkeys(names)]  # validate all names first
    out: dict[str, np.ndarray] = {}
    for name, fn in fns:
        try:
            out.update(fn(bars))
        except InsufficientHistory:
            keys = ["macd.line", "macd.signal", "macd.hist"] if name == "macd" else [name]
            if name.startswith("adx_"):
                n = name.split("_")[1]
                keys += [f"plus_di_{n}", f"minus_di_{n}"]
            out.update({k: np.full(len(bars), np.nan) for k in keys})
    return out
