from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from threading import Event

import pytest
from PySide6.QtWidgets import QApplication

from app.api.astronomy_api import SkyCalculator
from app.api.observing_plan import Constraints, compare_nights, plan_night
from app.api.observing_sites import ObservingSite, SiteStore, horizon_profile, site_timezone
from app.api.twilight import night_bounds
from app.config import config


VEGA = dict(id="vega", name="织女星", ra_deg=279.23, dec_deg=38.78)
OSLO = ObservingSite("奥斯陆", 59.91, 10.75, 25, "Europe/Oslo")


def test_local_solar_eclipse_maximum_type_and_time():
    calc = SkyCalculator()
    assert calc._ensure_loaded()
    central = timezone(timedelta(hours=-5))
    events = calc._compute_solar_eclipses(2024, central, 32.7767, -96.7970)
    april = next(e for e in events if e["date"] == "2024-04-08")
    assert april["local_kind"] == "日全食"
    peak = datetime.fromisoformat(april["local_maximum"])
    assert abs((peak - datetime(2024, 4, 8, 13, 42, 45, tzinfo=central)).total_seconds()) < 25
    oct_event = next(e for e in events if e["date"] == "2024-10-02")
    assert not oct_event["visible_local"] and oct_event["local_maximum"] is None
    annular = calc._compute_solar_eclipses(2023, timezone(timedelta(hours=-6)), 35.0844, -106.6504)
    assert next(e for e in annular if e["date"] == "2023-10-14")["local_kind"] == "日环食"


def test_system_zone_and_solar_day_follow_observed_date(monkeypatch):
    from app.core import time_utils
    from zoneinfo import ZoneInfo
    zone = ZoneInfo("America/New_York")
    monkeypatch.setattr(config, "utc_offset_minutes", None)
    monkeypatch.setattr(time_utils, "get_localzone", lambda: zone)
    assert time_utils.to_site(datetime(2026, 1, 10)).utcoffset() == timedelta(hours=-5)
    assert time_utils.to_site(datetime(2026, 7, 10)).utcoffset() == timedelta(hours=-4)
    assert ObservingSite.current().zone == zone.key
    calc = SkyCalculator()
    assert calc._ensure_loaded()
    for month, day, expected in ((3, 8, 23), (11, 1, 25)):
        start, end = calc._local_day_window(datetime(2026, month, day, 17, tzinfo=zone))
        assert (end - start) * 24 == pytest.approx(expected)
    monkeypatch.setattr(config, "utc_offset_minutes", -240)
    assert ObservingSite.current().zone == "UTC-04:00"


def test_planner_switching_back_after_site_change_invalidates_old_night(monkeypatch):
    from app.widgets import observing_planner as ui
    app = QApplication.instance() or QApplication([])
    widget = ui.ObservingPlanner()
    widget.set_targets([VEGA])
    widget.show()
    app.processEvents()
    widget.hide()
    widget.results = [object()]
    monkeypatch.setattr(config, "city_name", "新观测站")
    monkeypatch.setattr(config, "latitude", 23.1)
    widget.show()
    app.processEvents()
    assert "新观测站" in widget.site_picker.itemText(1)
    assert widget.sites[0].lat == 23.1 and not widget.results
    assert widget.compute.isEnabled() and not widget.make_schedule.isEnabled()
    widget.close()


@pytest.mark.parametrize("lat,lon,month,duration", [(51.5074, -0.1278, 6, 0), (69.6492, 18.9553, 12, 13.5)])
def test_astronomical_night_at_high_latitude(monkeypatch, lat, lon, month, duration):
    monkeypatch.setattr(config, "latitude", lat)
    monkeypatch.setattr(config, "longitude", lon)
    monkeypatch.setattr(config, "utc_offset_minutes", 60)
    calc = SkyCalculator()
    result = calc.get_best_window(datetime(2026, month, 21, 12))
    assert result["duration_hours"] == pytest.approx(duration, abs=0.15)
    if duration:
        start, end = result["intervals"][0]
        assert start.day == 21 and end.day == 22
        assert calc.get_best_window(datetime(2026, month, 22, 2))["intervals"] == result["intervals"]
        assert calc.get_sun_position(start)["altitude"] == pytest.approx(-18, abs=0.005)


def test_sites_persist_update_remove_validate_and_wrap(tmp_path):
    store = SiteStore(tmp_path / "sites.db")
    assert store.sites() == []
    profile = horizon_profile("350:20, 10:40, 180:0")
    site = replace(OSLO, horizon=profile)
    assert site.obstruction(0) == 30
    key = store.save(site)
    assert SiteStore(store.path).sites() == [replace(site, site_id=key)]
    with pytest.raises(ValueError, match="同名"):
        store.save(site)
    store.save(replace(site, name="观测台", elevation=500, site_id=key))
    assert store.sites()[0].elevation == 500
    store.remove(key)
    assert store.sites() == []
    for value in ("0:5,360:10", "60:nan", "100:95"):
        with pytest.raises(ValueError):
            horizon_profile(value)
    with pytest.raises(ValueError):
        replace(site, zone="Bogus/Study")


@pytest.mark.parametrize("day,hours", [(date(2026, 3, 28), 23), (date(2026, 10, 24), 25)])
def test_dst_nights_weather_mask_and_transit(day, hours):
    start, end = night_bounds(day, site_timezone(OSLO.zone))
    assert (end - start) == timedelta(hours=hours)
    weather = [{"time": start + timedelta(hours=i), "cloud": 0, "pop": 0} for i in range(hours)]
    row = plan_night(OSLO, day, [VEGA], weather, Constraints(5, 0))[0]
    assert len(row.altitude) == 6 * hours
    assert row.intervals("geometric") == row.intervals("usable") and any(row.usable)
    assert len(row.transit) >= 1
    assert not any(row.unconfirmed)
    assert all(t.tzinfo == site_timezone(OSLO.zone) for t in row.transit)
    unknown = plan_night(OSLO, day, [VEGA], [], Constraints(5, 0))[0]
    assert unknown.intervals("unconfirmed") == row.intervals("geometric")
    assert not any(unknown.usable)
    cloudy = plan_night(OSLO, day, [VEGA], [dict(w, cloud=100) for w in weather], Constraints(5, 0))[0]
    assert not any(cloudy.usable) and cloudy.reasons["云量超过上限"]
    blocked = plan_night(replace(OSLO, horizon=((0, 90),)), day, [VEGA], weather)[0]
    assert not any(blocked.geometric) and blocked.reasons["目标被地平线或遮挡阻挡"]


def test_compare_sites_nights_and_cancel_without_weather(monkeypatch):
    from app.api import stargazing_forecast
    monkeypatch.setattr(stargazing_forecast, "get_hourly_forecast", lambda *a, **k: pytest.fail("offline"))
    sites = [OSLO, ObservingSite("伦敦", 51.5, -0.12, 20, "Europe/London")]
    results = compare_nights(sites, date(2026, 11, 21), 2, [VEGA], Constraints(), False)
    assert len({(r.day, r.site.name) for r in results}) == 4
    assert not any(any(r.usable) for r in results)
    stop = Event()
    stop.set()
    assert compare_nights(sites, date(2026, 11, 21), 1, [VEGA], Constraints(), cancel=stop) == []


def test_moon_and_sun_have_target_specific_sky_conditions():
    targets = [{"id": k, "name": k, "ephemeris_key": k} for k in ("moon", "sun")]
    moon, sun = plan_night(OSLO, date(2026, 10, 24), targets, [], Constraints(0, 180))
    assert any(moon.geometric) and any(sun.geometric)
    assert moon.moon_min is None and sun.moon_min is None
    assert "-6°" in moon.light_condition and "高于地平线" in sun.light_condition


def test_widget_drives_calculation_and_discards_outdated_results(monkeypatch, tmp_path):
    from app.widgets import observing_planner as ui
    app = QApplication.instance() or QApplication([])
    tasks = []
    monkeypatch.setattr(ui, "run_in_background", lambda fn, **cb: tasks.append((fn, cb)))
    monkeypatch.setattr(ui, "SiteStore", lambda: SiteStore(tmp_path / "sites.db"))
    w = ui.ObservingPlanner()
    w.set_targets([VEGA])
    w.weather.setChecked(False)
    w.nights.setValue(1)
    w.calculate()
    fn, callbacks = tasks.pop()
    stale = fn()
    w.altitude.setValue(15)
    callbacks["on_finished"](stale)
    assert w.table.rowCount() == 0
    w.calculate()
    fn, callbacks = tasks.pop()
    callbacks["on_finished"](fn())
    assert w.table.rowCount() == 1 and w.curve.result.target["id"] == "vega"
    assert "待天气确认" in w.details.text()
    w.show()
    app.processEvents()
    assert not w.curve.grab().isNull()
