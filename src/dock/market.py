"""US market clock (NYSE/Nasdaq regular session) and headline indices."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
INDICES = {"^GSPC": "S&P 500", "^IXIC": "Nasdaq"}


def _nth(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta((weekday - first.weekday()) % 7 + 7 * (n - 1))


def _easter(y: int) -> date:
    a, b, c = y % 19, y // 100, y % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    l = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(y, month, day + 1)


def _observed(d: date) -> date:
    return d + timedelta({5: -1, 6: 1}.get(d.weekday(), 0))


def holidays(y: int) -> set[date]:
    """Scheduled full-day closures. One-off closures (e.g. days of mourning) aren't predictable."""
    new_year = date(y, 1, 1)
    days = {
        _nth(y, 1, 0, 3), _nth(y, 2, 0, 3), _easter(y) - timedelta(2),
        date(y, 5, 31) - timedelta(date(y, 5, 31).weekday()),
        _observed(date(y, 6, 19)), _observed(date(y, 7, 4)), _nth(y, 9, 0, 1),
        _nth(y, 11, 3, 4), _observed(date(y, 12, 25)),
    }
    if new_year.weekday() != 5:  # a Saturday New Year's Day is not made up on Friday
        days.add(_observed(new_year))
    return days


def close_time(d: date) -> time | None:
    """Closing time in New York on day d, or None if the market is shut all day."""
    off = holidays(d.year)
    if d.weekday() >= 5 or d in off:
        return None
    early = (d == _nth(d.year, 11, 3, 4) + timedelta(1)
             or (d.month, d.day) in ((7, 3), (12, 24)))
    return time(13) if early else time(16)


def session(now: datetime | None = None) -> dict:
    """Whether the regular session is open, and seconds until it next closes or opens."""
    now = (now or datetime.now(NY)).astimezone(NY)
    for i in range(15):
        d = now.date() + timedelta(i)
        close = close_time(d)
        if close is None:
            continue
        start, end = datetime.combine(d, time(9, 30), NY), datetime.combine(d, close, NY)
        if now < end:
            is_open = now >= start
            # timestamps, not datetime subtraction: that ignores DST changes within one zone
            left = (end if is_open else start).timestamp() - now.timestamp()
            return {"open": is_open, "seconds": int(left)}
    raise RuntimeError("no trading day in the next two weeks")
