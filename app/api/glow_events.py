"""Upcoming sunrise and sunset for a captured observing site."""

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.api.astronomy_api import SkyCalculator, _solar_apparent_longitude, radec_to_altaz, sky


@dataclass(frozen=True)
class GlowEvent:
    kind: str
    time: datetime
    azimuth: float  # Degrees clockwise from true north.


def _ephemeris_events(lat, lon, start, end, tz):
    from skyfield import almanac
    from skyfield.api import wgs84

    place = wgs84.latlon(lat, lon)
    observer = sky._earth + place
    sun = sky._planets["sun"]
    first, last = sky._ts.from_datetime(start), sky._ts.from_datetime(end)
    above_horizon = almanac.sunrise_sunset(sky._eph, place)
    # A polar transition can be brief, or have only one crossing in the window.
    above_horizon.step_days = 2 / (24 * 60)
    times, states = almanac.find_discrete(first, last, above_horizon)
    events = {"sunrise": None, "sunset": None}
    for instant, is_above in zip(times, states):
        kind = "sunrise" if is_above else "sunset"
        moment = instant.utc_datetime()
        if events[kind] is None and start <= moment < end:
            _, az, _ = observer.at(instant).observe(sun).apparent().altaz()
            events[kind] = GlowEvent(kind, moment.astimezone(tz), float(az.degrees) % 360)
    return events


def _approximate_events(lat, lon, start, end, tz):
    def position(t):
        solar_lon = _solar_apparent_longitude(SkyCalculator._julian_day(t))
        ra, dec = SkyCalculator._ecliptic_to_radec(solar_lon)
        return radec_to_altaz(ra, dec, lat, lon, t)

    # A sunrise/sunset is the upper limb crossing the apparent level horizon.
    def above(t):
        return position(t).alt_deg >= -0.8333

    events = {"sunrise": None, "sunset": None}
    previous, was_above = start, above(start)
    while previous < end and None in events.values():
        current = min(previous + timedelta(minutes=2), end)
        is_above = above(current)
        if was_above != is_above:
            kind = "sunrise" if is_above else "sunset"
            if events[kind] is None:
                left, right = previous, current
                while right - left > timedelta(seconds=1):
                    mid = left + (right - left) / 2
                    if above(mid) == was_above:
                        left = mid
                    else:
                        right = mid
                if right < end:
                    events[kind] = GlowEvent(kind, right.astimezone(tz), position(right).az_deg)
        previous, was_above = current, is_above
    return events


def next_glow_events(lat, lon, now):
    """Return the first actual sunrise and sunset within the next 48 hours.

    The caller supplies site coordinates and an aware reference time. Each event
    retains that time zone, including its DST rules. A missing crossing is None.
    """
    if (not isinstance(now, datetime) or now.utcoffset() is None
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                       and math.isfinite(v) for v in (lat, lon))
            or abs(lat) > 90 or abs(lon) > 180):
        return {"sunrise": None, "sunset": None}
    start = now.astimezone(timezone.utc)
    end = start + timedelta(hours=48)
    if sky._ensure_loaded():
        try:
            return _ephemeris_events(lat, lon, start, end, now.tzinfo)
        except (AttributeError, ImportError, ValueError) as exc:
            # For example, a date outside the range of the bundled ephemeris.
            logging.getLogger(__name__).debug("Solar ephemeris unavailable: %s", exc)
    return _approximate_events(lat, lon, start, end, now.tzinfo)
