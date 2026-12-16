"""Deterministic trade-plan engine: entry, stop loss, targets, quality gates and position sizing.

Pure functions, no I/O. The same code backs ``POST /v1/trade-plans/compute``, the trade-plan service
and the ``tradeplan-mcp`` tool.
"""

from advisor.tradeplan.engine import choose_entry_strategy, compute_trade_plan, win_probability
from advisor.tradeplan.models import (
    Direction,
    EntryStrategy,
    Horizon,
    MarketContext,
    PlanInputError,
    PlanParams,
    RiskProfile,
    StopMethod,
    TradePlan,
    TrailingStopParams,
    Trend,
)

__all__ = [
    "Direction",
    "EntryStrategy",
    "Horizon",
    "MarketContext",
    "PlanInputError",
    "PlanParams",
    "RiskProfile",
    "StopMethod",
    "TradePlan",
    "TrailingStopParams",
    "Trend",
    "choose_entry_strategy",
    "compute_trade_plan",
    "win_probability",
]
