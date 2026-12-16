"""New York Stock Exchange sessions (also used for Nasdaq and the other US cash-equity venues).

Rules (NYSE Rule 7.2 and the published holiday schedules):

* Holidays: New Year's Day, Martin Luther King Jr. Day (3rd Monday of January, from 1998),
  Washington's Birthday (3rd Monday of February), Good Friday, Memorial Day (last Monday of May),
  Juneteenth (from 2022), Independence Day, Labor Day (1st Monday of September), Thanksgiving
  (4th Thursday of November) and Christmas.
* A holiday on Sunday is observed on Monday; on Saturday, on the Friday before, except New Year's
  Day, which is then not observed (the Friday is the last day of the year).
* Early closes at 13:00: July 3 when it falls Monday-Thursday, the day after Thanksgiving, and
  December 24 when it falls Monday-Thursday.
* Unscheduled closures and one-off early-close changes are listed in ``SPECIAL_CLOSURES`` and
  ``SPECIAL_EARLY_CLOSES``. Future ones cannot be known: add them
  when the exchange announces them.
"""

from __future__ import annotations

from datetime import date, time, timedelta
from zoneinfo import ZoneInfo

from advisor.calendars.base import TradingCalendar

EARLY_CLOSE = time(13, 0)

SPECIAL_CLOSURES: dict[date, str] = {
    date(2001, 9, 11): "September 11 attacks",
    date(2001, 9, 12): "September 11 attacks",
    date(2001, 9, 13): "September 11 attacks",
    date(2001, 9, 14): "September 11 attacks",
    date(2004, 6, 11): "National Day of Mourning (Ronald Reagan)",
    date(2007, 1, 2): "National Day of Mourning (Gerald Ford)",
    date(2012, 10, 29): "Hurricane Sandy",
    date(2012, 10, 30): "Hurricane Sandy",
    date(2018, 12, 5): "National Day of Mourning (George H. W. Bush)",
    date(2025, 1, 9): "National Day of Mourning (Jimmy Carter)",
}

# One-off schedule changes to early closes: date → close time (None = a regular full day).
SPECIAL_EARLY_CLOSES: dict[date, time | None] = {
    date(2002, 7, 3): None,  # in 2002 the early close moved to Friday July 5
    date(2002, 7, 5): EARLY_CLOSE,
    date(2003, 12, 26): EARLY_CLOSE,
}


def easter(year: int) -> date:
    """Western (Gregorian) Easter Sunday; anonymous Gregorian algorithm."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month, day = divmod(h + ell - 7 * m + 114, 31)
    return date(year, month, day + 1)


def nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """The n-th ``weekday`` (Monday=0) of the month; n=-1 for the last."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    last = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def observed(d: date) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


class XNYS(TradingCalendar):
    code = "XNYS"
    tz = ZoneInfo("America/New_York")
    regular_open = time(9, 30)
    regular_close = time(16, 0)

    def _holidays(self, year: int) -> dict[date, str]:
        h: dict[date, str] = {}
        new_year = date(year, 1, 1)
        if new_year.weekday() != 5:  # Saturday: not observed
            h[observed(new_year)] = "New Year's Day"
        if year >= 1998:
            h[nth_weekday(year, 1, 0, 3)] = "Martin Luther King Jr. Day"
        h[nth_weekday(year, 2, 0, 3)] = "Washington's Birthday"
        h[easter(year) - timedelta(days=2)] = "Good Friday"
        h[nth_weekday(year, 5, 0, -1)] = "Memorial Day"
        if year >= 2022:
            h[observed(date(year, 6, 19))] = "Juneteenth"
        h[observed(date(year, 7, 4))] = "Independence Day"
        h[nth_weekday(year, 9, 0, 1)] = "Labor Day"
        h[nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"
        h[observed(date(year, 12, 25))] = "Christmas Day"
        h.update({d: name for d, name in SPECIAL_CLOSURES.items() if d.year == year})
        return h

    def _early_closes(self, year: int) -> dict[date, time]:
        candidates = [
            date(year, 7, 3),
            nth_weekday(year, 11, 3, 4) + timedelta(days=1),
            date(year, 12, 24),
        ]
        holidays = self.holidays(year)
        early = {
            d: EARLY_CLOSE for d in candidates if d.weekday() <= (4 if d.month == 11 else 3) and d not in holidays
        }
        for d, t in SPECIAL_EARLY_CLOSES.items():
            if d.year == year:
                if t is None:
                    early.pop(d, None)
                else:
                    early[d] = t
        return early
