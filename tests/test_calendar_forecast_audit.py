from datetime import datetime, timedelta, timezone

import pytest
from PySide6.QtWidgets import QApplication

from app.api import astronomy_api as astronomy
from app.api import event_engine
from app.config import config
from app.core import background_worker
from app.views import calendar_view, forecast_view


def test_cached_event_dates_follow_observing_timezone():
    calc = astronomy.SkyCalculator()
    if not calc._ensure_loaded():
        pytest.skip("需要随包的 DE421")
    results = []
    for offset in (480, -480, 480):
        config.utc_offset_minutes = offset
        calc.precompute_moon_phases(2026)
        moon = next(e for e in calc.get_moon_phase_events(2026)
                    if e["date"].startswith("2026-11") and "新月" in e["title"])
        spring = next(d for d, name, _ in astronomy.get_solar_terms(2026) if name == "立春")
        results.append((moon["date"], moon["detail"].split()[1], spring))
    assert results == [
        ("2026-11-09", "15:02", "2026-02-04"),
        ("2026-11-08", "23:02", "2026-02-03"),
        ("2026-11-09", "15:02", "2026-02-04"),
    ]


def test_eclipse_cache_is_scoped_to_site(monkeypatch):
    calc = astronomy.SkyCalculator()
    monkeypatch.setattr(calc, "_ensure_loaded", lambda: True)
    monkeypatch.setattr(calc, "_compute_lunar_eclipses",
                        lambda year, tz, lat, lon: [{"latitude": lat, "longitude": lon}])
    monkeypatch.setattr(calc, "_compute_solar_eclipses", lambda *args: [])
    config.latitude = 40
    a = calc.compute_eclipses(2026)
    config.latitude = -30
    assert calc.get_cached_eclipses() == []
    b = calc.compute_eclipses(2026)
    assert b != a and b == calc.get_cached_eclipses()
    config.latitude = 40
    assert calc.get_cached_eclipses() == a


def test_decreasing_longitude_and_local_meteor_date():
    if not astronomy.sky._ensure_loaded():
        pytest.skip("需要随包的 DE421")
    events = event_engine.compute_planetary_events(datetime(2026, 1, 8, tzinfo=timezone.utc), days=5)
    assert [e["date"] for e in events if e["title"] == "木星冲日"] == ["2026-01-10"]
    late = datetime(2026, 12, 14, 23, tzinfo=timezone(timedelta(hours=-8)))
    assert any("双子座" in e["title"] for e in event_engine.compute_meteor_showers(late, days=0))


def test_calendar_discards_old_site_warmup_and_follows_today(monkeypatch):
    app = QApplication.instance() or QApplication([])
    now = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)
    monkeypatch.setattr(calendar_view, "site_now", lambda: now)
    monkeypatch.setattr(calendar_view.sky, "get_all_events", lambda: [])
    monkeypatch.setattr(calendar_view.CalendarView, "_refresh_today", lambda self: None)
    jobs = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda fn, on_finished, on_error: jobs.append(on_finished))
    view = calendar_view.CalendarView()
    old_finish = jobs[-1]
    now += timedelta(minutes=1)
    view._check_date()
    assert view._current_date == now.date() and view._selected_day == 1
    new_finish = jobs[-1]
    assert old_finish is not new_finish
    new_finish((2027, []))
    old_finish((2026, [{"title": "旧地点", "date": "2026-12-31", "type": "月相"}]))
    assert view._base_year == 2027 and view._all_events == []
    app.processEvents()


def test_forecast_switch_site_during_hourly_and_astronomy(monkeypatch):
    app = QApplication.instance() or QApplication([])
    now = datetime(2026, 11, 18, 10, tzinfo=timezone.utc)
    monkeypatch.setattr(forecast_view, "site_now", lambda: now)
    jobs = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda fn, on_finished, on_error: jobs.append((fn, on_finished, on_error)))
    seen_times = []
    sky = forecast_view.sky
    monkeypatch.setattr(sky, "get_sun_times", lambda dt: {"sunrise": "07:45"})
    monkeypatch.setattr(sky, "get_moon_times", lambda dt: {})
    monkeypatch.setattr(sky, "get_planet_positions", lambda dt: seen_times.append(dt) or [])
    monkeypatch.setattr(sky, "get_moon_phase", lambda dt: {"name": "新月"})
    view = forecast_view.ForecastView()
    for latitude in (45, -30):
        config.latitude = latitude
        view._update_hourly()
        view._update_astronomy()
    (old_hourly, old_astro, hourly, astro) = jobs
    astro[1](astro[0]())
    hourly[1](([], {}))
    old_astro[1](({"sunrise": "03:01"}, {}, [], {}))
    old_hourly[2](OSError("旧地点错误"))
    assert view.sunrise_label.text() == "07:45"
    assert "旧地点" not in view.hourly_label.text()
    assert seen_times == [now.replace(hour=22)]
    app.processEvents()
