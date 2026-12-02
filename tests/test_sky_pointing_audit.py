from datetime import datetime, timedelta, timezone
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import (QApplication, QFileDialog, QLabel, QMessageBox, QProgressBar,
                               QVBoxLayout, QWidget)

from app.api import device_pointing
from app.config import config
from app.core import background_worker
from app.views.settings_view import SettingsView
from app.views.sky_view import SkyView
from app.widgets.guide_card import GuidePanel
from app.widgets.sky_scene import SceneSnapshot


@pytest.fixture
def qt(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(config, "save", lambda: None)
    monkeypatch.setattr(background_worker, "run_in_background", lambda *a, **kw: None)
    monkeypatch.setattr(background_worker, "run_scene_background", lambda *a, **kw: None)
    return app


def wait_for(app, condition):
    end = monotonic() + 2
    while not condition() and monotonic() < end:
        app.processEvents()
        sleep(0.005)
    assert condition()


def test_guide_uses_visible_scene_positions(qt, monkeypatch):
    view = SkyView()
    view._guide_panel = GuidePanel({"score_known": False, "stargazing_index": 0}, view)
    assert view._guide_panel.findChild(QProgressBar).isHidden()
    assert "—" in [label.text() for label in view._guide_panel.findChildren(QLabel)]
    chart = view.star_chart
    goto = Mock()
    monkeypatch.setattr(chart, "guide_goto", goto)
    chart._planets = [{"name": "木星", "altitude": 54, "azimuth": 105}]
    target = {"name": "🪐 木星", "body_name": "木星", "type": "planet", "altitude": 37, "azimuth": 233}
    view._on_guide_goto(target)
    goto.assert_called_once_with(54, 105)
    chart._planets[0]["synthetic"] = True
    view._on_guide_goto(target)
    assert goto.call_count == 1
    assert "尚不可见" in view._guide_panel._goto_message.text()
    chart._show_planets = False
    view._on_guide_goto(target)
    assert "图层" in view._guide_panel._goto_message.text()


def test_export_captures_displayed_snapshot_before_file_dialog(qt, tmp_path, monkeypatch):
    view = SkyView()
    stamp = datetime(2031, 1, 2, 3, 4, tzinfo=timezone(timedelta(hours=-4)))
    visible = SceneSnapshot(observed_at=stamp, city="测试观测点", longitude=-70, latitude=-20,
                            device_name="双筒", stars=[{"name": "目标星", "altitude": 30, "azimuth": 80}],
                            planets=[{"name": "占位行星", "synthetic": True}])
    view.star_chart.set_simulation_time(stamp + timedelta(hours=1))
    view._scene.apply(visible)
    output = tmp_path / "log.txt"

    def choose_file(*args):
        view._scene.apply(SceneSnapshot())
        return str(output), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose_file)
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    view._export_log()
    log = output.read_text(encoding="utf-8")
    for value in ["时间模拟", "2031-01-02 03:04:00-04:00", "测试观测点", "双筒", "目标星"]:
        assert value in log
    assert "占位行星" not in log


def test_only_complete_serial_angle_pairs_are_accepted():
    parse = device_pointing.parse_pointing_line
    assert parse("alt=4.52e1 az=1.8e2") == (45.2, 180.0)
    assert parse("12 -90") == (12, 270)
    for raw in ['{"alt":2, "az":45', '{"alt":true,"az":1}', "error 5 at COM8", "0,0,0,1"]:
        assert parse(raw) is None


def test_saved_missing_port_open_failure_and_disconnection(qt, monkeypatch):
    config.pro_settings.update(pointing_enabled=True, pointing_port="COM8", pointing_baud=115200)
    monkeypatch.setattr(device_pointing.SerialPointingSource, "available_ports",
                        staticmethod(lambda: [("COM3", "Other")]))
    open_port = Mock(side_effect=OSError("port unavailable"))
    monkeypatch.setattr(device_pointing.serial, "Serial", open_port)
    view = SettingsView()
    wait_for(qt, lambda: not view.pointing_enable.isChecked())
    assert open_port.call_args.args == ("COM8", 115200)
    assert "port unavailable" in view.pointing_status.text()
    assert not config.pro_settings["pointing_enabled"]

    unplug = Event()
    received = []

    class Device:
        sent = False

        def readline(self):
            if not self.sent:
                self.sent = True
                return b"35,270\n"
            if unplug.wait(.1):
                raise OSError("unplugged")
            return b""

        def close(self):
            pass

    monkeypatch.setattr(device_pointing.serial, "Serial", lambda *a, **k: Device())
    view.pointing_changed.connect(lambda alt, az: received.append((alt, az)))
    view.pointing_enable.setChecked(True)
    wait_for(qt, lambda: received)
    assert received == [(35, 270)]
    unplug.set()
    wait_for(qt, lambda: not view.pointing_enable.isChecked())
    assert "unplugged" in view.pointing_status.text()
    assert not config.pro_settings["pointing_enabled"]


def test_old_session_cannot_publish_after_reconnect(qt, monkeypatch):
    source = device_pointing.SerialPointingSource()
    finished = Event()
    handle = Mock()
    handle.readline.side_effect = lambda: b"" if not finished.wait(.03) else b"1,2"
    monkeypatch.setattr(device_pointing.serial, "Serial", lambda *a, **k: handle)
    got, ended = Mock(), Mock()
    source.pointing.connect(got)
    source.disconnected.connect(ended)
    source.start("COM8")
    previous = source._stop
    source._sample.emit(previous, 10, 42)
    source._connection.emit(previous, "旧串口已断开", True)
    source.start("COM3")
    qt.processEvents()
    source.stop()
    got.assert_not_called()
    ended.assert_not_called()


def test_startup_restores_pointing_without_navigating(qt, monkeypatch):
    from app import main_window
    config.pro_settings.update(pointing_enabled=True, pointing_port="COM8", pointing_baud=57600)
    start = Mock(return_value=True)
    monkeypatch.setattr(device_pointing.SerialPointingSource, "start", start)
    monkeypatch.setattr(main_window, "safe_single_shot", lambda *a: None)
    window = main_window.MainWindow()
    window._lazy_init()
    assert window.stacked.currentWidget() is window._views["sky"]
    start.assert_called_once_with("COM8", 57600)
    window._get_or_create_view("settings")
    start.assert_called_once()


def test_sidebar_queries_use_selected_time_and_ignore_late_live_results(qt, monkeypatch):
    from app.api import astronomy_api
    config.mode = "professional"
    container = QWidget()
    view = SkyView(QVBoxLayout(container))
    jobs = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda target, on_finished, on_error=None: jobs.append((target, on_finished)))
    view._force_refresh_aircraft()
    assert len(jobs) == 1
    _, old_aircraft = jobs.pop()
    stamp = datetime(2030, 1, 1, 12, tzinfo=timezone.utc)
    view.star_chart.set_simulation_time(stamp)
    view._force_refresh_aircraft()
    old_aircraft(([], "empty"))
    assert "模拟" in view.ac_label.text()
    assert not jobs
    dso = Mock(return_value=[{"id": "M31", "mag": 3.4, "observing_hint": "光污染较强"}])
    monkeypatch.setattr(astronomy_api, "filter_dso_for_night", dso)
    view._refresh_dso_list()
    compute, done = jobs.pop()
    done(compute())
    assert dso.call_args.args == (stamp,)
    assert dso.call_args.kwargs["mag_limit"] == view.star_chart._device_config["mag_limit"]
    assert "光污染较强" in view.dso_list_label.text()
    assert "⚠️" not in view.dso_list_label.text()
    # The shared Beijing fixture is UTC+8. The query above still uses the same instant.
    assert "01/01 20:00" in view.dso_list_label.text()


def test_sky_toolbar_steps_an_elapsed_hour_across_repeated_local_hour(qt, monkeypatch):
    from zoneinfo import ZoneInfo
    from app.core import time_utils

    monkeypatch.setattr(time_utils, "site_tz", lambda: ZoneInfo("America/New_York"))
    view = SkyView()
    first = datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)
    view.star_chart.set_simulation_time(first)
    view.time_fwd_btn.click()
    second = view.star_chart.current_time()
    assert (second.hour, second.minute, second.fold) == (1, 30, 1)
    assert second.timestamp() - first.timestamp() == 3600
    view.time_back_btn.click()
    assert view.star_chart.current_time().timestamp() == first.timestamp()


def test_atmosphere_error_clears_all_previous_site_readings(qt, monkeypatch):
    config.mode = "professional"
    container = QWidget()
    view = SkyView(QVBoxLayout(container))
    results = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda target, on_finished, on_error: results.append(on_finished))
    view._refresh_atmosphere()
    view._refresh_atmosphere()
    weather = {"current": {"seeing": 2, "rating_label": "旧数据", "advice": ["旧建议"]},
               "hourly": [{"seeing": 2}]}
    view._on_atmos_done(weather)
    results[1]({"error": "offline"})
    results[0](weather)
    assert view.atmos_seeing_label.text() == "暂无数据"
    assert not view.atmos_rating_label.text() and not view.atmos_detail.text()
    assert not view.atmos_advice.text() and not view.atmos_chart._data
