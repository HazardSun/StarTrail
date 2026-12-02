from datetime import date

import pytest
from PySide6.QtWidgets import QApplication

from app.api.astronomy_api import SkyCalculator
from app.core import background_worker
from app.views import calendar_view
from app.views.calendar_view import CalendarCell, CalendarView, EventCard


def moon(day):
    return {"date": day, "title": "🌑 新月", "type": "月相", "detail": ""}


def layout_widgets(layout, widget_type):
    widgets = (layout.itemAt(i).widget() for i in range(layout.count()))
    return [widget for widget in widgets if isinstance(widget, widget_type)]


@pytest.mark.parametrize("year_job_last", [False, True])
def test_precise_events_replace_shifted_dates_and_keep_browsed_year(monkeypatch, year_job_last):
    app = QApplication.instance() or QApplication([])
    jobs = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda target, on_finished, on_error: jobs.append((target, on_finished)))
    monkeypatch.setattr(CalendarView, "_refresh_today", lambda self: None)
    monkeypatch.setattr(calendar_view, "_site_today", lambda: date(2026, 11, 9))

    initial = [moon("2026-11-10"), moon("2027-01-08")]
    precise = [moon("2026-11-09"), moon("2027-01-07")]
    catalogs = iter([initial, precise])
    sky = calendar_view.sky
    monkeypatch.setattr(sky, "get_all_events", lambda: next(catalogs))
    monkeypatch.setattr(sky, "compute_eclipses", lambda year: [])
    monkeypatch.setattr(sky, "precompute_moon_phases", lambda year: [])
    monkeypatch.setattr(sky, "precompute_events", lambda days: [])
    monkeypatch.setattr(sky, "get_moon_phase_events", lambda year: [initial[1]])

    view = CalendarView()
    view._on_day_clicked(9)
    assert not layout_widgets(view.event_list_layout, EventCard)
    assert not view._today_events_lbl.text()
    view._ensure_year_events(2027)
    (warm, apply_warm), (browse, apply_browse) = jobs
    year_events = browse()  # 执行真实年份查询，包括模块级节气接口。
    results = [(apply_browse, year_events), (apply_warm, warm())]
    if year_job_last:
        results.reverse()
    for apply_snapshot, snapshot in results:
        apply_snapshot(snapshot)

    assert [e for e in view._all_events if e["type"] == "月相"] == precise
    assert len([e for e in view._all_events if e["type"] == "节气"]) == 24
    cells = {cell.day: cell for cell in layout_widgets(view.grid_layout, CalendarCell)}
    assert cells[9].events == [precise[0]]
    assert cells[10].events == []
    assert [card._event for card in layout_widgets(view.event_list_layout, EventCard)] == [precise[0]]
    assert "新月" in view._today_events_lbl.text()
    view._on_view_changed("month")
    assert [card._event for card in layout_widgets(view.event_list_layout, EventCard)] == [precise[0]]
    app.processEvents()


def test_precise_snapshot_published_during_estimation_wins(monkeypatch):
    calc = SkyCalculator()
    if not calc._ensure_loaded():
        pytest.skip("需要本地 DE421 星历")
    convert = calc._to_utc

    def publish_then_convert(dt):
        # 模拟精算任务在初算已错过缓存、尚未发布结果时完成。
        monkeypatch.setattr(calc, "_to_utc", convert)
        assert calc.precompute_moon_phases(2026)
        return convert(dt)

    monkeypatch.setattr(calc, "_to_utc", publish_then_convert)
    events = calc.get_moon_phase_events(2026)
    november = [e["date"] for e in events if e["title"] == "🌑 新月"
                and e["date"].startswith("2026-11")]
    assert november == ["2026-11-09"]
    assert calc.get_moon_phase_events(2026) == events
