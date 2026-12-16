from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from advisor.calendars import ALWAYS_OPEN, NYSE, WEEKDAYS_UTC, CalendarRangeError, calendar_for
from advisor.calendars.xnys import easter

NY = ZoneInfo("America/New_York")


def ny(y, m, d, hh=0, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=NY)


# Published NYSE holiday schedules.
PUBLISHED = {
    2024: ["2024-01-01", "2024-01-15", "2024-02-19", "2024-03-29", "2024-05-27", "2024-06-19", "2024-07-04",
           "2024-09-02", "2024-11-28", "2024-12-25"],
    2025: ["2025-01-01", "2025-01-09", "2025-01-20", "2025-02-17", "2025-04-18", "2025-05-26", "2025-06-19",
           "2025-07-04", "2025-09-01", "2025-11-27", "2025-12-25"],
    2026: ["2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
           "2026-09-07", "2026-11-26", "2026-12-25"],
}


@pytest.mark.parametrize("year", PUBLISHED)
def test_published_holidays(year):
    assert sorted(d.isoformat() for d in NYSE.holidays(year)) == PUBLISHED[year]


def test_published_early_closes():
    assert sorted(NYSE.early_closes(2025)) == [date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24)]
    # 2026: July 3 is the observed Independence Day, so no early close that week.
    assert sorted(NYSE.early_closes(2026)) == [date(2026, 11, 27), date(2026, 12, 24)]


@pytest.mark.parametrize(
    ("d", "session"),
    [
        (date(2021, 12, 31), True),  # New Year's Day 2022 is a Saturday: not observed
        (date(2021, 12, 24), False),  # Christmas 2021 is a Saturday: observed Friday
        (date(2021, 6, 18), True),  # Juneteenth starts in 2022
        (date(2022, 6, 20), False),  # Juneteenth 2022 is a Sunday: observed Monday
        (date(2010, 12, 31), True),  # New Year's Day 2011 is a Saturday: not observed
    ],
)
def test_observance_rules(d, session):
    assert NYSE.is_session(d) is session


@pytest.mark.parametrize(
    ("year", "expected"), [(2024, date(2024, 3, 31)), (2025, date(2025, 4, 20)), (2038, date(2038, 4, 25)),
                           (2008, date(2008, 3, 23)), (2011, date(2011, 4, 24))]
)
def test_easter(year, expected):
    assert easter(year) == expected


def test_add_sessions_skips_weekends_and_holidays():
    assert NYSE.add_sessions(date(2026, 12, 21), 5) == date(2026, 12, 29)  # skips Christmas and the weekend
    assert NYSE.add_sessions(date(2026, 12, 29), -5) == date(2026, 12, 21)
    assert NYSE.add_sessions(date(2026, 12, 26), 0) == date(2026, 12, 26)
    assert NYSE.add_sessions(date(2026, 12, 26), 1) == date(2026, 12, 28)  # from a Saturday
    assert NYSE.next_session(date(2026, 11, 25)) == date(2026, 11, 27)
    assert NYSE.previous_session(date(2026, 1, 20)) == date(2026, 1, 16)


def test_sessions_range():
    assert NYSE.sessions(date(2026, 12, 24), date(2026, 12, 29)) == [
        date(2026, 12, 24), date(2026, 12, 28), date(2026, 12, 29)
    ]


def test_open_close_across_dst_and_early_close():
    assert NYSE.open_close(date(2026, 3, 6)) == (datetime(2026, 3, 6, 14, 30, tzinfo=UTC),
                                                datetime(2026, 3, 6, 21, 0, tzinfo=UTC))
    assert NYSE.open_close(date(2026, 3, 9)) == (datetime(2026, 3, 9, 13, 30, tzinfo=UTC),
                                                datetime(2026, 3, 9, 20, 0, tzinfo=UTC))
    assert NYSE.close(date(2026, 11, 27)) == datetime(2026, 11, 27, 18, 0, tzinfo=UTC)  # 13:00 ET
    with pytest.raises(ValueError, match="not a XNYS session"):
        NYSE.open_close(date(2026, 12, 25))


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (ny(2026, 12, 15, 15, 59), date(2026, 12, 14)),  # session still open
        (ny(2026, 12, 15, 16, 0), date(2026, 12, 15)),  # at the close
        (ny(2026, 12, 15, 23, 0), date(2026, 12, 15)),
        (ny(2026, 12, 19, 12, 0), date(2026, 12, 18)),  # Saturday
        (ny(2026, 12, 21, 9, 0), date(2026, 12, 18)),  # Monday before the open
        (ny(2026, 12, 24, 13, 0), date(2026, 12, 24)),  # early close
        (ny(2026, 12, 25, 18, 0), date(2026, 12, 24)),  # holiday
    ],
)
def test_last_completed_session(now, expected):
    assert NYSE.last_completed_session(now) == expected


def test_sessions_missing():
    friday = date(2026, 12, 18)
    assert NYSE.sessions_missing(friday, ny(2026, 12, 21, 15, 0)) == 0  # Monday's session not over yet
    assert NYSE.sessions_missing(friday, ny(2026, 12, 21, 16, 30)) == 1
    assert NYSE.sessions_missing(friday, ny(2026, 12, 29, 17, 0)) == 6  # 21-24, 28, 29
    assert NYSE.sessions_missing(date(2026, 12, 30), ny(2026, 12, 29, 17, 0)) == 0  # data newer than clock
    with pytest.raises(ValueError, match="timezone"):
        NYSE.last_completed_session(datetime(2026, 12, 29))


def test_range():
    with pytest.raises(CalendarRangeError):
        NYSE.is_session(date(1999, 12, 31))
    with pytest.raises(CalendarRangeError):
        NYSE.add_sessions(date(2099, 12, 30), 5)


def test_always_open_and_weekdays():
    sat = date(2026, 12, 19)
    assert ALWAYS_OPEN.is_session(sat) and ALWAYS_OPEN.is_session(date(2026, 12, 25))
    assert ALWAYS_OPEN.open_close(sat) == (datetime(2026, 12, 19, tzinfo=UTC), datetime(2026, 12, 20, tzinfo=UTC))
    assert ALWAYS_OPEN.last_completed_session(datetime(2026, 12, 20, 0, 0, tzinfo=UTC)) == sat
    assert not WEEKDAYS_UTC.is_session(sat) and WEEKDAYS_UTC.is_session(date(2026, 12, 25))
    assert WEEKDAYS_UTC.approximate and not NYSE.approximate


@pytest.mark.parametrize(
    ("exchange", "asset_class", "expected"),
    [
        ("NASDAQ", "equity", NYSE), ("xnys", "equity", NYSE), (" NYSE Arca ", "etf", NYSE), ("BATS", None, NYSE),
        ("COINBASE", "crypto", ALWAYS_OPEN), (None, "fx", WEEKDAYS_UTC),
        ("XLON", "equity", WEEKDAYS_UTC), (None, "equity", WEEKDAYS_UTC),
    ],
)
def test_calendar_for(exchange, asset_class, expected):
    assert calendar_for(exchange, asset_class) is expected


def test_matches_exchange_calendars_2000_2030():
    xc = pytest.importorskip("exchange_calendars")
    ref = xc.get_calendar("XNYS", start="2000-01-01", end="2030-12-31")
    ref_sessions = [s.date() for s in ref.sessions]
    assert NYSE.sessions(date(2000, 1, 1), date(2030, 12, 31)) == ref_sessions
    for s in ref.sessions:
        expected = (ref.session_open(s).to_pydatetime(), ref.session_close(s).to_pydatetime())
        assert NYSE.open_close(s.date()) == expected, s.date()


def test_regular_hours_on_ordinary_days():
    d = date(2026, 12, 15)
    open_, close = NYSE.open_close(d)
    assert (open_.astimezone(NY).time(), close.astimezone(NY).time()) == (time(9, 30), time(16, 0))
    assert close - open_ == timedelta(hours=6, minutes=30)
