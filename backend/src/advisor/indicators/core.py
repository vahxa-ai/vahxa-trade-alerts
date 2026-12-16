"""Core technical indicators on numpy arrays.

Conventions (they match TA-Lib's defaults, which the tests use as a reference):
- every function returns an array the same length as its input, ``NaN`` during warm-up
- SMA(n) starts at index n−1
- EMA(n) uses α = 2/(n+1) and is seeded with the SMA of the first n values
- Wilder smoothing (RSI, ATR, ADX) uses α = 1/n, seeded with the mean of the first n values
- NaN inputs are not supported; callers pass clean bars
"""

from __future__ import annotations

import numpy as np

from advisor.indicators.bars import InsufficientHistory


def _check(x: np.ndarray, n: int, need: int | None = None) -> None:
    if n < 1:
        raise ValueError("period must be >= 1")
    need = n if need is None else need
    if len(x) < need:
        raise InsufficientHistory(f"need at least {need} bars, have {len(x)}")


def _nan(n: int) -> np.ndarray:
    return np.full(n, np.nan)


def sma(x: np.ndarray, n: int) -> np.ndarray:
    _check(x, n)
    out = _nan(len(x))
    c = np.cumsum(np.insert(x.astype(float), 0, 0.0))
    out[n - 1 :] = (c[n:] - c[:-n]) / n
    return out


def _seeded_recursive(x: np.ndarray, n: int, alpha: float, start: int) -> np.ndarray:
    """EMA-style recursion over x[start:], seeded with the mean of x[start:start+n]."""
    out = _nan(len(x))
    seed_end = start + n
    if len(x) < seed_end:
        raise InsufficientHistory(f"need at least {seed_end} bars, have {len(x)}")
    prev = float(np.mean(x[start:seed_end]))
    out[seed_end - 1] = prev
    for i in range(seed_end, len(x)):
        prev = prev + alpha * (x[i] - prev)
        out[i] = prev
    return out


def ema(x: np.ndarray, n: int) -> np.ndarray:
    _check(x, n)
    return _seeded_recursive(np.asarray(x, float), n, 2.0 / (n + 1), 0)


def wilder(x: np.ndarray, n: int, start: int = 0) -> np.ndarray:
    """Wilder's moving average (RMA), α = 1/n, over x[start:]."""
    _check(x, n, start + n)
    return _seeded_recursive(np.asarray(x, float), n, 1.0 / n, start)


def true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    """TR[i] = max(H−L, |H−C[i−1]|, |L−C[i−1]|). TR[0] is NaN (no previous close)."""
    out = _nan(len(close))
    prev = close[:-1]
    h, lo = high[1:], low[1:]
    out[1:] = np.maximum(h - lo, np.maximum(np.abs(h - prev), np.abs(lo - prev)))
    return out


def atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, n: int = 14) -> np.ndarray:
    _check(close, n, n + 1)
    return wilder(true_range(high, low, close), n, start=1)


def rsi(close: np.ndarray, n: int = 14) -> np.ndarray:
    """Wilder's RSI. When there has been neither a gain nor a loss over the window, RSI is 50."""
    _check(close, n, n + 1)
    d = np.diff(np.asarray(close, float), prepend=np.nan)
    gains = np.where(d > 0, d, 0.0)
    losses = np.where(d < 0, -d, 0.0)
    gains[0] = losses[0] = np.nan
    ag, al = wilder(gains, n, start=1), wilder(losses, n, start=1)
    out = _nan(len(close))
    valid = ~np.isnan(ag)
    total = ag[valid] + al[valid]
    with np.errstate(divide="ignore", invalid="ignore"):
        out[valid] = np.where(total > 0, 100.0 * ag[valid] / total, 50.0)
    return out


def macd(close: np.ndarray, fast: int = 12, slow: int = 26, signal: int = 9) -> dict[str, np.ndarray]:
    """MACD line (EMA fast − EMA slow), signal (EMA of the line) and histogram."""
    if fast >= slow:
        raise ValueError("fast period must be shorter than slow period")
    _check(close, slow, slow + signal - 1)
    line = ema(close, fast) - ema(close, slow)
    sig = _nan(len(close))
    first = slow - 1  # first index where the line exists
    sig[first:] = _seeded_recursive(line[first:], signal, 2.0 / (signal + 1), 0)
    return {"line": line, "signal": sig, "hist": line - sig}


def adx(high: np.ndarray, low: np.ndarray, close: np.ndarray, n: int = 14) -> dict[str, np.ndarray]:
    """Wilder's ADX with +DI and −DI. ADX starts at index 2n−1."""
    _check(close, n, 2 * n)
    up = np.diff(high, prepend=np.nan)
    down = -np.diff(low, prepend=np.nan)
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    plus_dm[0] = minus_dm[0] = np.nan
    tr = true_range(high, low, close)
    # Wilder's running sums and averages differ only by the factor n, which cancels in the ratio.
    s_tr, s_p, s_m = wilder(tr, n, 1), wilder(plus_dm, n, 1), wilder(minus_dm, n, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = np.where(s_tr > 0, 100.0 * s_p / s_tr, 0.0)
        mdi = np.where(s_tr > 0, 100.0 * s_m / s_tr, 0.0)
        di_sum = pdi + mdi
        dx = np.where(di_sum > 0, 100.0 * np.abs(pdi - mdi) / di_sum, 0.0)
    pdi[np.isnan(s_tr)] = mdi[np.isnan(s_tr)] = dx[np.isnan(s_tr)] = np.nan
    return {"adx": wilder(dx, n, start=n), "plus_di": pdi, "minus_di": mdi}


def obv(close: np.ndarray, volume: np.ndarray) -> np.ndarray:
    """On-balance volume, starting from the first bar's volume."""
    direction = np.sign(np.diff(np.asarray(close, float), prepend=close[0]))
    signed = direction * volume
    signed[0] = volume[0]
    return np.cumsum(signed)


def log_return_std(close: np.ndarray, n: int = 20) -> np.ndarray:
    """Rolling standard deviation (ddof=1) of daily log returns: σ_daily for volatility stops."""
    _check(close, n, n + 1)
    r = np.diff(np.log(np.asarray(close, float)), prepend=np.nan)
    out = _nan(len(close))
    for i in range(n, len(close)):
        out[i] = np.std(r[i - n + 1 : i + 1], ddof=1)
    return out
