from datetime import datetime, timezone

from PySide6.QtWidgets import QApplication

from app.config import config
from app.core import background_worker
from app.views import calendar_view


def test_today_tracks_date_and_site_when_workers_finish_out_of_order(monkeypatch):
    app = QApplication.instance() or QApplication([])
    now = datetime(2026, 11, 9, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(calendar_view, "site_now", lambda: now)
    sky = calendar_view.sky
    monkeypatch.setattr(sky, "get_all_events", lambda: [
        {"date": "2026-11-09", "title": "新月", "type": "月相", "detail": ""},
        {"date": "2026-11-24", "title": "满月", "type": "月相", "detail": ""},
    ])
    monkeypatch.setattr(sky, "get_moon_phase", lambda dt: (
        {"phase": 0, "name": "新月", "illumination": "0%"} if dt.day == 9 else
        {"phase": 0.5, "name": "满月", "illumination": "100%"}
    ))
    monkeypatch.setattr(sky, "get_planet_positions", lambda dt: [])
    monkeypatch.setattr(sky, "get_satellite_positions", lambda dt: [])
    monkeypatch.setattr(calendar_view, "get_nearby_sites",
                        lambda city: [(city + "观测地", 10, "郊区", "")])
    monkeypatch.setattr(calendar_view.CalendarView, "_load_eclipses_async", lambda self: None)
    jobs = []

    def submit(target, on_finished=None, on_error=None):
        jobs.append((target, on_finished, on_error))

    monkeypatch.setattr(background_worker, "run_in_background", submit)

    config.city_name = "北京"
    view = calendar_view.CalendarView()
    view.on_show()
    assert len(jobs) == 2
    for target, done, _ in jobs:
        done(target())
    assert "新月" in view.moon_indicator.text()
    assert "月光干扰小" in view._today_astro_lbl.text()
    assert "新月" in view._today_events_lbl.text()

    now = now.replace(day=24)
    view.on_show()
    old_astro, old_sites = jobs[2:]
    old_site_result = old_sites[0]()
    config.city_name = "上海"
    config.latitude, config.longitude = 31.23, 121.47
    view.on_show()
    assert len(jobs) == 6
    for target, done, _ in jobs[4:]:
        done(target())
    old_sites[1](old_site_result)
    old_astro[1](([], {"phase": 0, "name": "旧月相", "illumination": "0%"}))
    old_astro[2](RuntimeError("旧地点请求失败"))
    assert "上海 · 11/24" in view._today_title.text()
    assert "满月" in view._today_events_lbl.text()
    assert "新月" not in view._today_events_lbl.text()
    assert "满月" in view.moon_indicator.text() and "100%" in view.moon_indicator.text()
    assert "月光偏亮" in view._today_astro_lbl.text()
    assert "上海观测地" in view._today_sat_lbl.text()
    app.processEvents()
