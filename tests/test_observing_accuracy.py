from datetime import datetime, timedelta, timezone
import json
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from skyfield.api import EarthSatellite, load, wgs84

from app.api import astronomy_api
from app.api.astronomy_api import SkyCalculator, radec_to_altaz
from app.config import config
from app.widgets.gl_hybrid_chart import GLHybridChart


def test_packaged_constellations_include_the_southern_triangle():
    lines = astronomy_api.get_constellation_lines()
    assert len(lines) == 88
    segments = lines["南三角座"]
    assert len(segments) == 3
    endpoints = [tuple(s[i:i + 2]) for s in segments for i in (0, 2)]
    assert len(set(endpoints)) == 3
    assert all(endpoints.count(p) == 2 for p in endpoints)


def test_legacy_hyg_distance_does_not_become_a_measured_distance(tmp_path, monkeypatch):
    rows = [{"d": 326156.0, "l": 1000.0, "m": 7}, {"d": 8.6, "l": 25.0, "m": -1.4}]
    (tmp_path / astronomy_api.HYG_STARS_FILE).write_text(json.dumps(rows), encoding="utf-8")
    monkeypatch.setattr(astronomy_api, "DATA_DIR", tmp_path)
    monkeypatch.setattr(astronomy_api, "_HYG_LOADED", False)
    monkeypatch.setattr(astronomy_api, "HYG_ROWS", [])
    monkeypatch.setattr(astronomy_api, "HYG_BY_MAG", [])
    astronomy_api._load_hyg_stars()
    unknown, known = astronomy_api.HYG_ROWS
    assert unknown["d"] is None and unknown["l"] is None
    assert known == rows[1]


def test_naive_julian_day_uses_observing_site(monkeypatch):
    monkeypatch.setattr(config, "utc_offset_minutes", -210)
    local = datetime(2000, 1, 1, 8, 30)
    assert SkyCalculator.get_jd(local) == 2451545
    assert SkyCalculator.get_mjd(local) == 51544.5


def test_missing_ephemeris_keeps_coordinates_and_moonrise_valid(monkeypatch):
    sky = SkyCalculator()
    monkeypatch.setattr(sky, "_ensure_loaded", lambda: False)
    monkeypatch.setattr(sky, "get_moon_phase", lambda dt: {"phase": 0.9})
    dt = datetime(2026, 11, 18, 17)
    assert sky.get_moon_times(dt)["moonrise"] == "03:36"
    assert 0 <= sky.get_sun_position(dt)["azimuth"] < 360
    assert 0 <= sky.get_moon_position(dt)["azimuth"] < 360
    stars = sky.get_bright_stars_altaz(dt)
    assert stars and all(0 <= star["azimuth"] < 360 for star in stars)
    assert sky.get_minor_bodies(dt) == []


def test_altaz_at_zenith_and_western_sky():
    for lat in range(-90, 91):
        target = radec_to_altaz(8, lat, lat, 0, lst_hours=8)
        assert target.alt_deg == pytest.approx(90, abs=2e-6)
    assert radec_to_altaz(0, 0, 0, 0, lst_hours=6).az_deg == pytest.approx(270)


def test_winter_polar_night_is_distinct_from_midnight_sun(monkeypatch):
    sky = SkyCalculator()
    monkeypatch.setattr(sky, "_ensure_loaded", lambda: False)
    monkeypatch.setattr(config, "latitude", 80)
    winter = datetime(2026, 12, 21)
    summer = datetime(2026, 6, 21)
    assert sky.get_sun_times(winter)["polar_state"] == "night"
    assert sky.get_best_window(winter)["duration_hours"] > 12
    assert sky.get_sun_times(summer)["polar_state"] == "day"


@pytest.mark.parametrize("ephemeris", [True, False])
def test_short_night_has_no_inverted_window(monkeypatch, ephemeris):
    sky = SkyCalculator()
    monkeypatch.setattr(config, "latitude", 60)
    if not ephemeris:
        monkeypatch.setattr(sky, "_ensure_loaded", lambda: False)
    result = sky.get_best_window(datetime(2026, 6, 21, 23))
    assert (result["start"], result["end"], result["duration_hours"]) == ("--:--", "--:--", 0)


def test_pass_predictions_use_actual_crossings_and_current_timezone(monkeypatch):
    sky = SkyCalculator()
    tle = ("ISS",
           "1 25544U 98067A   26293.66080995  .00008635  00000+0  16489-3 0  9997",
           "2 25544  51.6326  39.1774 0006750 287.9320  72.0932 15.48959761591200")
    monkeypatch.setattr(sky, "_fetch_tle", lambda: {25544: tle})
    start = datetime(2026, 10, 21, 14, tzinfo=timezone.utc)
    ts = load.timescale()
    sat = EarthSatellite(tle[1], tle[2], tle[0], ts)
    observer = wgs84.latlon(config.latitude, config.longitude)
    times, kinds = sat.find_events(observer, ts.from_datetime(start),
                                   ts.from_datetime(start + timedelta(days=1)), 10)
    rise = next(t.utc_datetime() for t, kind in zip(times, kinds) if kind == 0)
    site_pass = sky.predict_satellite_passes(25544, start)[0]
    assert site_pass["start"] == (rise + timedelta(hours=8)).strftime("%H:%M")
    monkeypatch.setattr(config, "utc_offset_minutes", 0)
    assert sky.predict_satellite_passes(25544, start)[0]["start"] == rise.strftime("%H:%M")
    assert sky.predict_satellite_passes(25544, rise - timedelta(seconds=1))[0]["start"] == rise.strftime("%H:%M")
    assert sky.predict_satellite_passes(25544, rise + timedelta(seconds=2))[0]["start"] != rise.strftime("%H:%M")


def test_gl_star_layer_and_pitch_limits(monkeypatch):
    app = QApplication.instance() or QApplication([])
    chart = GLHybridChart()
    chart.set_show("stars", False)
    chart._st_cnt = 1
    program = Mock()
    monkeypatch.setattr(chart, "_sp", program, raising=False)
    chart._draw_stars_gl()
    program.bind.assert_not_called()
    for alt in (-90, 90):
        chart.set_look_direction(alt, 123)
        key = Qt.Key.Key_Up if alt == 90 else Qt.Key.Key_Down
        QTest.keyClick(chart, key)
        assert chart._rot_x + 30 == alt
    app.processEvents()
