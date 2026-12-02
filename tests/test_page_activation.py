import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import config
from app.core import background_worker


@pytest.fixture
def jobs(monkeypatch):
    app = QApplication.instance() or QApplication([])
    pending = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda target, on_finished, on_error: pending.append((target, on_finished, on_error)))
    yield pending


def test_revisiting_calendar_reuses_rows_and_keyboard_opens_selected_day(jobs):
    from app.views.calendar_view import CalendarView, EventCard
    view = CalendarView()
    row = view.event_list.findChild(EventCard)
    assert row is not None
    assert row.heightForWidth(220) >= row.heightForWidth(500)
    view.on_show()
    assert view.event_list.findChild(EventCard) is row
    QTest.keyClick(row, Qt.Key.Key_Return)
    assert view._view_mode == "day"
    assert view._selected_day == int(row._event["date"][-2:])


def test_revisiting_specialty_reuses_matching_result_and_runs_latest_request(jobs):
    from app.views.specialty_view import SpecialtyView
    view = SpecialtyView()
    view.on_show()
    view.on_show()
    assert len(jobs) == 1
    view.when.setDateTime(view.when.dateTime().addDays(1))
    view.when.setDateTime(view.when.dateTime().addSecs(60))
    assert len(jobs) == 1
    jobs[0][1]("旧时刻")
    assert len(jobs) == 2
    jobs[1][1]("新时刻")
    view.on_show()
    assert len(jobs) == 2 and view.texts[0].text() == "新时刻"
    config.longitude += 1
    view.on_show()
    assert len(jobs) == 3


def test_weather_and_moon_updates_share_one_dark_window_job(jobs):
    from app.views.forecast_view import ForecastView
    view = ForecastView()
    view._update_pro_data()
    view._update_pro_data()
    assert len(jobs) == 1
    view._cached_moon_phase = {"phase": .25}
    jobs[0][1]({})
    assert "0.250" in view.pro_info.text()
    view._update_pro_data()
    assert len(jobs) == 1
    config.latitude += 1
    view._update_pro_data()
    assert len(jobs) == 2


def test_forecast_details_load_on_selection_and_reuse_current_site(jobs):
    from app.views.forecast_view import ForecastView
    view = ForecastView()
    view.show()
    try:
        assert view.gauge._level_label() == "等待天气"
        view._update_breakdown([("降水", "80%", 30)])
        assert view._cloud_widget is view._glow_widget is view._score_rows is None
        view.tabs.setCurrentIndex(3)
        rows = view._score_rows
        assert rows["降水"]["deduct"].text() == "-30"
        view.tabs.setCurrentIndex(1)
        cloud = view.cloud_map
        assert len(jobs) == 1 and view._glow_widget is None
        view.tabs.setCurrentIndex(2)
        glow = view.glow_card
        assert len(jobs) == 2
        view.tabs.setCurrentIndex(1)
        assert view.cloud_map is cloud and len(jobs) == 2
        view.tabs.setCurrentIndex(3)
        view._update_breakdown([])
        assert view._score_rows is rows and rows["降水"]["val"].text() == "--"
        config.latitude += 1
        view.tabs.setCurrentIndex(2)
        assert view.glow_card is glow and len(jobs) == 3
        view.tabs.setCurrentIndex(1)
        assert len(jobs) == 4
    finally:
        view.close()


def test_serial_enumeration_keeps_manual_edits_and_idle_watch_is_stopped(jobs, monkeypatch):
    from app.api.device_pointing import SerialPointingSource
    from app.views.settings_view import SettingsView
    monkeypatch.setattr(SerialPointingSource, "is_available", staticmethod(lambda: True))
    view = SettingsView()
    assert not view._point_watch.isActive()
    view.pointing_port.setEditText("COM99")
    jobs[0][1]([("COM1", "serial")])
    assert view.pointing_port.currentText() == "COM99"
    assert view.pointing_port.findText("COM1") >= 0
