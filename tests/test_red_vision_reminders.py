from datetime import datetime, timedelta, timezone
import numpy as np
import pytest
from PySide6.QtCore import QElapsedTimer, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit, QVBoxLayout, QWidget

from app.api.observing_reminders import ReminderStore
from app.config import config
from app.core.night_vision import NightVision


def pixels(widget):
    im = widget.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    return np.frombuffer(im.bits(), np.uint8).reshape(-1, 4).max(axis=0)[:3].tolist()


def assert_red(widget):
    red, green, blue = pixels(widget)
    assert 2 < red <= 150 and (green, blue) == (0, 0)


def wait_for_popup(popup):
    timer = QElapsedTimer()
    timer.start()
    while not popup.isVisible() and timer.elapsed() < 2000:
        QTest.qWait(10)
    assert popup.isVisible() and QTest.qWaitForWindowExposed(popup, 2000)


def test_dialog_form_and_popup_pixels_restore():
    app = QApplication.instance() or QApplication([])
    ctrl = NightVision.instance()
    main = QWidget()
    lay = QVBoxLayout(main)
    combo = QComboBox()
    combo.addItems(["Alpha", "Beta"])
    lay.addWidget(combo)
    main.setStyleSheet("background:white; color:blue")
    main.show()
    app.processEvents()
    before = pixels(main)
    previous_native = app.testAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    try:
        ctrl.set_enabled(True)
        form = QDialog(main)
        QVBoxLayout(form).addWidget(QLineEdit("Blue input form"))
        form.show()
        app.processEvents()
        assert_red(main)
        assert_red(form)
        combo.showPopup()
        app.processEvents()
        popup = combo.view().window()
        # Windows can display a separate animation window before exposing the list.
        for window in app.topLevelWidgets():
            if window.isVisible() and window.metaObject().className() in ("QRollEffect", "QFadeEffect"):
                assert_red(window)
        wait_for_popup(popup)
        assert_red(popup)
        combo.hidePopup()
        assert app.testAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    finally:
        ctrl.set_enabled(False)
    assert pixels(main) == before
    assert app.testAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs) == previous_native
    combo.showPopup()
    try:
        wait_for_popup(popup)
        assert pixels(popup)[1] > 0
    finally:
        combo.hidePopup()
        form.close()
        main.close()


def test_main_saved_red_mode_and_new_observing_page(monkeypatch):
    from app import main_window
    from app.widgets.star_chart import StarChart
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(main_window, "safe_single_shot", lambda *a: None)
    monkeypatch.setattr(config, "save", lambda: None)
    monkeypatch.setitem(config.pro_settings, "night_vision", True)
    monkeypatch.setitem(config.pro_settings, "gl_renderer", True)
    window = main_window.MainWindow()
    try:
        window.show()
        app.processEvents()
        assert window.night_button.isChecked()
        chart = window._views["sky"]
        assert isinstance(chart.star_chart, StarChart) and not chart.view_3d_btn.isEnabled()
        chart._restore_3d_view()
        assert isinstance(chart.star_chart, StarChart)
        for key in ("sky", "observing", "forecast", "calendar", "specialty", "equipment", "settings"):
            view = window._get_or_create_view(key)
            assert view is not None
            window.stacked.setCurrentWidget(view)
            app.processEvents()
            assert_red(window)
        monkeypatch.setattr(chart, "_ensure_gl_chart", lambda *a: None)
        window.night_button.click()
        assert not config.pro_settings["night_vision"] and config.pro_settings["gl_renderer"]
        assert chart.view_3d_btn.isEnabled()
        assert pixels(window)[1] > 20
        window.night_button.click()
        assert_red(window)
    finally:
        NightVision.instance().set_enabled(False)


def test_saved_reminder_claim_once_on_resume_and_cancel(tmp_path):
    path = tmp_path / "alerts.db"
    store = ReminderStore(path)
    now = datetime.now(timezone.utc)
    start, end = now + timedelta(minutes=20), now + timedelta(hours=2)
    store.add("北京", "M31", "仙女座星系", start, end, "Asia/Shanghai", "天气通过")
    store.add("北京", "M31", "仙女座星系", start, end, "Asia/Shanghai", "天气待确认")
    reopened = ReminderStore(path)
    pending = reopened.pending(now.timestamp())
    assert len(pending) == 1 and pending[0].status == "天气待确认"
    assert not reopened.claim_due(start.timestamp() - 1)
    alert = reopened.claim_due(start.timestamp() + 500)
    assert len(alert) == 1 and alert[0].target == "仙女座星系"
    assert not store.claim_due(start.timestamp() + 501)
    store.add("北京", "M42", "猎户座星云", start, end, "Asia/Shanghai", "天气通过")
    assert not store.claim_due(end.timestamp())
    store.cancel(store.pending(now.timestamp())[0].key)
    assert not reopened.pending(now.timestamp())
    with pytest.raises(ValueError):
        store.add("北京", "M31", "目标", now - timedelta(hours=2), now - timedelta(hours=1), "UTC", "")


def test_alert_service_fires_without_open_workbench(monkeypatch, tmp_path):
    from app.widgets import observing_reminders as ui
    app = QApplication.instance() or QApplication([])
    store = ReminderStore(tmp_path / "alerts.db")
    monkeypatch.setattr(ui, "ReminderStore", lambda: store)
    now = datetime.now(timezone.utc)
    store.add("伦敦", "vega", "织女星", now - timedelta(seconds=30), now + timedelta(minutes=20),
              "Europe/London", "天气通过")
    window = QWidget()
    service = ui.ReminderService(window)
    app.processEvents()
    dialogs = window.findChildren(QDialog)
    assert len(dialogs) == 1 and dialogs[0].isVisible() and dialogs[0].windowTitle() == "观测窗口已开始"
    service.poll()
    assert len(window.findChildren(QDialog)) == 1


def test_planner_saves_selected_local_window(monkeypatch, tmp_path):
    from app.widgets import observing_planner as ui
    from app.api.observing_sites import ObservingSite
    from app.api.observing_plan import TargetNight
    from collections import Counter
    app = QApplication.instance() or QApplication([])
    w = ui.ObservingPlanner()
    w.reminders = ReminderStore(tmp_path / "store.db")
    start = datetime.now(timezone.utc) + timedelta(hours=1)
    end = start + timedelta(minutes=10)
    target = {"id": "M31", "name": "仙女座星系"}
    site = ObservingSite("试验台", 10, 20, 0, "UTC")
    r = TargetNight(site, start.date(), target, [start, end], [45], [2], [True], [False],
                    [True], [], 45, Counter(), "天文黑夜")
    w.results = [r]
    w._show_row(0)
    w.set_alert.click()
    alerts = w.reminders.pending(start.timestamp() - 5)
    assert len(alerts) == 1 and alerts[0].start == start.timestamp()
    assert alerts[0].target == target["name"] and alerts[0].status == "天气待确认"
