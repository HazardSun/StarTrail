from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.api import glow_events
from app.config import config


BEIJING = timezone(timedelta(hours=8))


@pytest.fixture(params=["ephemeris", "approximation"])
def calculator(request, monkeypatch):
    if request.param == "approximation":
        monkeypatch.setattr(glow_events.sky, "_ensure_loaded", lambda: False)
    else:
        assert glow_events.sky._ensure_loaded()
    return glow_events.next_glow_events


def test_next_events_at_captured_site_even_when_app_changes_location(calculator, monkeypatch):
    monkeypatch.setattr(config, "latitude", -75)
    monkeypatch.setattr(config, "longitude", 0)
    monkeypatch.setattr(config, "utc_offset_minutes", -420)
    now = datetime(2026, 6, 21, 12, tzinfo=BEIJING)
    events = calculator(39.90, 116.40, now)
    morning, evening = events["sunrise"], events["sunset"]
    assert morning.kind == "sunrise" and evening.kind == "sunset"
    assert morning.time.tzinfo == evening.time.tzinfo == BEIJING
    assert morning.time.date() == date(2026, 6, 22)
    assert evening.time.date() == now.date()
    assert 4.5 < morning.time.hour + morning.time.minute / 60 < 5
    assert 19.5 < evening.time.hour + evening.time.minute / 60 < 20
    assert 50 < morning.azimuth < 65
    assert 295 < evening.azimuth < 310


@pytest.mark.parametrize("month", [6, 12])
def test_polar_day_and_night_have_no_crossings(calculator, month):
    assert calculator(80, 20, datetime(2026, month, 21, tzinfo=timezone.utc)) == {
        "sunrise": None, "sunset": None,
    }


def test_polar_spring_can_have_a_sunrise_without_a_sunset(calculator):
    now = datetime(2026, 3, 18, tzinfo=timezone.utc)
    events = calculator(90, 0, now)
    assert events["sunrise"].time.date() == now.date()
    assert events["sunset"] is None


def test_site_zone_follows_dst_after_midnight(calculator):
    new_york = ZoneInfo("America/New_York")
    now = datetime(2026, 3, 7, 21, tzinfo=new_york)
    events = calculator(40.7, -74.0, now)
    assert now.utcoffset() == timedelta(hours=-5)
    for event in events.values():
        assert event.time.date() == date(2026, 3, 8)
        assert event.time.utcoffset() == timedelta(hours=-4)
    assert events["sunrise"].time.hour == 7


@pytest.mark.parametrize("lat,lon,now", [
    (39.9, 116.4, datetime(2026, 3, 7)),
    (float("nan"), 0, datetime(2026, 3, 7, tzinfo=timezone.utc)),
    (0, 190, datetime(2026, 3, 7, tzinfo=timezone.utc)),
])
def test_unknown_site_or_reference_supplies_no_events(lat, lon, now):
    assert glow_events.next_glow_events(lat, lon, now) == {"sunrise": None, "sunset": None}
