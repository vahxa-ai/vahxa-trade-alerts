"""Exchange trading calendars."""

from __future__ import annotations

from advisor.calendars.base import AlwaysOpen, CalendarRangeError, TradingCalendar, WeekdaysUTC
from advisor.calendars.xnys import XNYS

ALWAYS_OPEN = AlwaysOpen()
WEEKDAYS_UTC = WeekdaysUTC()
NYSE = XNYS()

# Exchange codes as providers and users write them → calendar. US cash-equity venues share NYSE's
# holiday schedule.
_BY_EXCHANGE: dict[str, TradingCalendar] = {
    code: NYSE
    for code in (
        "XNYS", "NYSE", "XNAS", "NASDAQ", "NASDAQGS", "NASDAQGM", "NASDAQCM", "NMS", "NGM", "NCM",
        "XASE", "AMEX", "NYSEAMERICAN", "NYSE AMERICAN", "ARCX", "NYSEARCA", "NYSE ARCA", "ARCA", "PCX",
        "BATS", "BZX", "CBOE", "XCBO", "IEX", "IEXG",
    )
}


def calendar_for(exchange: str | None, asset_class: str | None = None) -> TradingCalendar:
    """The calendar to count sessions with. Unknown exchanges get ``WEEKDAYS_UTC`` (approximate)."""
    if asset_class == "crypto":
        return ALWAYS_OPEN
    if asset_class == "fx":
        return WEEKDAYS_UTC
    if exchange:
        cal = _BY_EXCHANGE.get(exchange.strip().upper())
        if cal is not None:
            return cal
    return WEEKDAYS_UTC


__all__ = [
    "ALWAYS_OPEN",
    "NYSE",
    "WEEKDAYS_UTC",
    "CalendarRangeError",
    "TradingCalendar",
    "calendar_for",
]
