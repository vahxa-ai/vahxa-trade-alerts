"""Horizon defaults and fixed constants of the trade-plan engine (``ARCHITECTURE.md`` §5.6)."""

from advisor.tradeplan.models import Horizon

# Entry expires after N bars (trading days).
ENTRY_VALID_BARS = {Horizon.intraday: 1, Horizon.swing: 5, Horizon.position: 10, Horizon.long_term: 20}

# k in "entry − k·ATR" for the atr stop method.
ATR_STOP_MULTIPLE = {Horizon.intraday: 1.0, Horizon.swing: 2.0, Horizon.position: 2.5, Horizon.long_term: 3.0}

# Exit if the price has not reached +0.5R within N trading days.
TIME_STOP_DAYS = {Horizon.intraday: 1, Horizon.swing: 10, Horizon.position: 30, Horizon.long_term: 90}
TIME_STOP_MIN_PROGRESS_R = 0.5

# Volatility stop: entry ∓ z·σ_daily·√(holding days)·entry, holding days = time-stop days.
VOLATILITY_STOP_Z = 2.0

PULLBACK_ZONE_ATR = 0.25  # zone = EMA20 ± 0.25·ATR
BREAKOUT_BUFFER_ATR = 0.1  # buy-stop at resistance + 0.1·ATR
BREAKOUT_VOLUME_MULTIPLE = 1.5
SUPPORT_ENTRY_BUFFER_ATR = 0.1  # limit at support + 0.1·ATR
STOP_BUFFER_ATR = 0.25  # structural stops sit 0.25·ATR beyond the level
TARGET_SNAP_BUFFER_ATR = 0.1  # targets snap to resistance − 0.1·ATR
COMPOSITE_MIN_ATR = 1.0
COMPOSITE_MAX_ATR = 3.0
MARKET_ENTRY_MIN_CONFIDENCE = 0.7  # market entry only for a high-confidence signal already in the zone
LIQUIDITY_MAX_ADV_FRACTION = 0.01  # at most 1 % of average daily volume

# Cold-start win probability (ARCHITECTURE.md §4) when no calibrated p is available.
COLD_START_P_BASE = 0.4
COLD_START_P_SLOPE = 0.2
