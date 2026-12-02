"""Astronomical darkness between consecutive local noons; times are aware."""
from datetime import datetime, time, timedelta, timezone


def night_bounds(day, tz):
    return (datetime.combine(day, time(12), tzinfo=tz).astimezone(timezone.utc),
            datetime.combine(day + timedelta(days=1), time(12), tzinfo=tz).astimezone(timezone.utc))


def _segments(start, end, dark, changes):
    spans = []
    entered = start if dark else None
    for at, new_dark in changes:
        if new_dark and entered is None:
            entered = at
        elif not new_dark and entered is not None:
            spans.append((entered, at))
            entered = None
    if entered is not None:
        spans.append((entered, end))
    return spans


def dark_intervals(calculator, lat, lon, day, tz):
    from app.api.astronomy_api import approximate_sun_altitude

    start, end = night_bounds(day, tz)
    if calculator._ensure_loaded():
        try:
            from skyfield import almanac
            from skyfield.api import wgs84
            a, b = (calculator._ts.from_datetime(t) for t in (start, end))
            state = almanac.dark_twilight_day(calculator._eph, wgs84.latlon(lat, lon))
            times, levels = almanac.find_discrete(a, b, state)
            spans = _segments(start, end, state(a) == 0,
                              ((t.utc_datetime(), level == 0) for t, level in zip(times, levels)))
            return spans, False
        except ValueError:
            pass

    def dark_at(t):
        return approximate_sun_altitude(lat, lon, t) < -18

    changes = []
    prev, previous_dark = start, dark_at(start)
    while prev < end:
        now = min(prev + timedelta(minutes=10), end)
        current_dark = dark_at(now)
        if current_dark != previous_dark:
            left, right = prev, now
            while (right - left).total_seconds() > 1:
                mid = left + (right - left) / 2
                if dark_at(mid) == previous_dark:
                    left = mid
                else:
                    right = mid
            changes.append((right, current_dark))
        prev, previous_dark = now, current_dark
    return _segments(start, end, dark_at(start), changes), True
