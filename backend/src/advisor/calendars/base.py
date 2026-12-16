"""Trading sessions: which dates an exchange trades, and when each session opens and closes."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from zoneinfo import ZoneInfo


class CalendarRangeError(ValueError):
    """The date is outside the years the calendar's rules are valid for."""


class TradingCalendar(ABC):
    code: str
    tz: ZoneInfo
    regular_open: time
    regular_close: time  # time(0) means midnight at the end of the day
    first_year = 2000
    last_year = 2099
    weekend: frozenset[int] = frozenset({5, 6})
    approximate = False  # True when holidays are not modelled

    @abstractmethod
    def _holidays(self, year: int) -> dict[date, str]: ...

    def _early_closes(self, year: int) -> dict[date, time]:
        return {}

    # -- per-year tables ------------------------------------------------------------------------

    def _check(self, d: date) -> None:
        if not self.first_year <= d.year <= self.last_year:
            raise CalendarRangeError(f"{self.code} covers {self.first_year}-{self.last_year}, not {d}")

    def holidays(self, year: int) -> dict[date, str]:
        """Weekday closures in ``year``, with their names."""
        self._check(date(year, 1, 1))
        return _cached_holidays(self, year)

    def early_closes(self, year: int) -> dict[date, time]:
        self._check(date(year, 1, 1))
        return _cached_early(self, year)

    # -- sessions -------------------------------------------------------------------------------

    def is_session(self, d: date) -> bool:
        self._check(d)
        return d.weekday() not in self.weekend and d not in _cached_holidays(self, d.year)

    def next_session(self, d: date) -> date:
        """The first session strictly after ``d``."""
        d += timedelta(days=1)
        while not self.is_session(d):
            d += timedelta(days=1)
        return d

    def previous_session(self, d: date) -> date:
        """The last session strictly before ``d``."""
        d -= timedelta(days=1)
        while not self.is_session(d):
            d -= timedelta(days=1)
        return d

    def add_sessions(self, d: date, n: int) -> date:
        """Move ``n`` sessions from ``d`` (``d`` itself need not be a session; ``n=0`` returns it)."""
        step = self.next_session if n > 0 else self.previous_session
        for _ in range(abs(n)):
            d = step(d)
        return d

    def sessions(self, start: date, end: date) -> list[date]:
        """Sessions with ``start <= d <= end``."""
        out = []
        d = start
        while d <= end:
            if self.is_session(d):
                out.append(d)
            d += timedelta(days=1)
        return out

    def open_close(self, d: date) -> tuple[datetime, datetime]:
        """Open and close of session ``d`` in UTC."""
        if not self.is_session(d):
            raise ValueError(f"{d} is not a {self.code} session")
        close_t = _cached_early(self, d.year).get(d, self.regular_close)
        open_ = datetime.combine(d, self.regular_open, self.tz)
        close_day = d + timedelta(days=1) if close_t == time(0) else d
        close = datetime.combine(close_day, close_t, self.tz)
        return open_.astimezone(UTC), close.astimezone(UTC)

    def close(self, d: date) -> datetime:
        return self.open_close(d)[1]

    def last_completed_session(self, now: datetime) -> date:
        """The latest session whose close is at or before ``now``."""
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        d = now.astimezone(self.tz).date()
        if not self.is_session(d) or self.close(d) > now:
            d = self.previous_session(d)
        return d

    def sessions_missing(self, last_data_session: date, now: datetime) -> int:
        """How many completed sessions came after ``last_data_session`` (0 = data is current)."""
        latest = self.last_completed_session(now)
        if latest <= last_data_session:
            return 0
        return len(self.sessions(last_data_session + timedelta(days=1), latest))

    def __repr__(self) -> str:
        return f"<TradingCalendar {self.code}>"


@cache
def _cached_holidays(cal: TradingCalendar, year: int) -> dict[date, str]:
    return {d: name for d, name in cal._holidays(year).items() if d.weekday() not in cal.weekend}


@cache
def _cached_early(cal: TradingCalendar, year: int) -> dict[date, time]:
    return cal._early_closes(year)


class AlwaysOpen(TradingCalendar):
    """Trades every day, midnight to midnight UTC (crypto)."""

    code = "ALWAYS_OPEN"
    tz = ZoneInfo("UTC")
    regular_open = time(0)
    regular_close = time(0)
    weekend = frozenset()

    def _holidays(self, year: int) -> dict[date, str]:
        return {}


class WeekdaysUTC(TradingCalendar):
    """Monday to Friday, midnight to midnight UTC, no holidays: FX, and exchanges not modelled yet."""

    code = "WEEKDAYS_UTC"
    tz = ZoneInfo("UTC")
    regular_open = time(0)
    regular_close = time(0)
    approximate = True

    def _holidays(self, year: int) -> dict[date, str]:
        return {}
