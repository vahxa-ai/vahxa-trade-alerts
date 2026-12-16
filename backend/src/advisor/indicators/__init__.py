"""Technical indicators, swing points, support/resistance and the engine's market context.

Pure numpy, no I/O. Used by the indicators endpoint, ``technicals-mcp`` and the trade-plan service.
"""

from advisor.indicators.bars import Bars, InsufficientHistory
from advisor.indicators.context import classify_trend, market_context
from advisor.indicators.levels import Level, Levels, SwingPoint, support_resistance, swing_points
from advisor.indicators.registry import UnknownIndicator, compute

__all__ = [
    "Bars",
    "InsufficientHistory",
    "Level",
    "Levels",
    "SwingPoint",
    "UnknownIndicator",
    "classify_trend",
    "compute",
    "market_context",
    "support_resistance",
    "swing_points",
]
