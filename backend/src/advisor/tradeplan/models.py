"""Inputs and outputs of the trade-plan engine (``specs/ARCHITECTURE.md`` §5).

Plain dataclasses, so the engine has no dependency on the web layer. ``contract.py`` maps them to
and from the generated REST models.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum

from advisor.calendars import NYSE, TradingCalendar


class Direction(StrEnum):
    long = "long"
    short = "short"


class Horizon(StrEnum):
    intraday = "intraday"
    swing = "swing"
    position = "position"
    long_term = "long_term"


class EntryStrategy(StrEnum):
    market = "market"
    pullback = "pullback"
    breakout = "breakout"
    limit_at_support = "limit_at_support"
    scale_in = "scale_in"


class StopMethod(StrEnum):
    atr = "atr"
    swing = "swing"
    support_resistance = "support_resistance"
    percent = "percent"
    volatility = "volatility"
    composite = "composite"


class Trend(StrEnum):
    up = "up"
    down = "down"
    range = "range"


class PlanInputError(ValueError):
    """The inputs cannot produce a plan (the API answers 422)."""


@dataclass(frozen=True)
class MarketContext:
    """What the engine knows about the instrument at ``as_of``.

    ``support`` and ``resistance`` are ordered **strongest first** (the order the technical agent and
    ``find_support_resistance`` return them in). They may include levels on either side of the price.
    """

    symbol: str
    last_price: float
    atr: float
    as_of: datetime
    ema20: float | None = None
    support: tuple[float, ...] = ()
    resistance: tuple[float, ...] = ()
    swing_low: float | None = None
    swing_high: float | None = None
    trend: Trend | None = None
    consolidating: bool = False  # tight range just under resistance (above support for shorts)
    sigma_daily: float | None = None  # stdev of daily returns, e.g. 0.02 = 2 %
    adv20: float | None = None  # average daily volume in shares, 20 days
    tick_size: float = 0.01
    analyst_target: float | None = None  # mean analyst price target
    fair_value: float | None = None  # DCF fair value (mid)
    next_earnings: date | None = None
    win_probability: float | None = None  # calibrated p, if the caller has one
    confidence: float | None = None  # consolidated confidence C; mapped to p when no p is given
    calibrated: bool = False
    # Sessions for entry expiry, time stops and data freshness. The session of the data is the UTC
    # date of ``as_of`` (right for US markets whatever time of day providers stamp daily bars with).
    calendar: TradingCalendar = NYSE


@dataclass(frozen=True)
class RiskProfile:
    account_equity: float | None = None
    risk_per_trade_pct: float = 1.0  # percent of equity, 1.0 = 1 %
    max_position_pct: float = 10.0
    allow_short: bool = False


@dataclass(frozen=True)
class TrailingStopParams:
    enabled: bool = True
    method: str = "atr_chandelier"
    activate_at_r: float = 1.0
    atr_multiplier: float = 3.0


@dataclass(frozen=True)
class PlanParams:
    """``TradePlanParams``. ``None`` means "use the horizon default" (see ``defaults.py``)."""

    horizon: Horizon = Horizon.swing
    entry_strategy: EntryStrategy | None = None
    stop_method: StopMethod = StopMethod.composite
    atr_multiplier: float | None = None
    percent_stop: float | None = None
    target_r_multiples: tuple[float, ...] = (1.5, 3.0)
    min_reward_risk: float = 2.0
    trailing_stop: TrailingStopParams = field(default_factory=TrailingStopParams)
    time_stop_days: int | None = None
    risk_profile: RiskProfile = field(default_factory=RiskProfile)
    risk_modifier: float = 1.0  # from the risk agent, 0.5–1.0


@dataclass(frozen=True)
class ScaleInLeg:
    price: float
    fraction: float


@dataclass(frozen=True)
class Entry:
    type: EntryStrategy
    order_type: str
    price: float
    zone_low: float | None = None
    zone_high: float | None = None
    trigger: str | None = None
    valid_until: datetime | None = None
    scale_in: tuple[ScaleInLeg, ...] = ()


@dataclass(frozen=True)
class Stop:
    price: float
    method: StopMethod
    distance: float
    distance_pct: float
    atr_multiple: float
    rationale: str


@dataclass(frozen=True)
class Target:
    label: str
    price: float
    r_multiple: float
    exit_fraction: float
    basis: str


@dataclass(frozen=True)
class RiskReward:
    risk_per_share: float
    reward_to_first_target: float
    weighted_reward_risk: float
    expected_value_r: float | None
    win_probability: float | None


@dataclass(frozen=True)
class PositionSizing:
    shares: int
    notional: float
    risk_amount: float
    pct_of_equity: float
    capped_by: str  # risk_budget | max_position | liquidity | none


@dataclass(frozen=True)
class TradePlan:
    symbol: str
    direction: Direction
    horizon: Horizon
    reference_price: float
    entry: Entry
    stop: Stop
    targets: tuple[Target, ...]
    trailing_stop: TrailingStopParams | None
    time_stop_days: int | None
    risk_reward: RiskReward
    position_sizing: PositionSizing | None
    invalidation: str
    actionable: bool
    warnings: tuple[str, ...]
    computed_at: datetime
