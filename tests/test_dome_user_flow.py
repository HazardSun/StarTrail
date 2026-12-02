"""Exercise the observer's dome through the visible Windows sky-page controls."""
from datetime import datetime, timezone
import json
from math import acos, cos, degrees, radians, sin
from time import monotonic

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication
from shiboken6 import isValid

from app import config as settings
from app.main_window import MainWindow
from app.widgets.body_detail_panel import BodyDetailPanel


def load_profile(tmp_path, monkeypatch, saved):
    path = tmp_path / "config.json"
    monkeypatch.setattr(settings, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(settings, "CONFIG_FILE", path)
    path.write_text(json.dumps({"mode": "beginner", "pro_settings": {"gl_renderer": False, **saved}}),
                    encoding="utf-8")
    loaded = settings.Config()
    for key in ("pro_settings", "_last_saved"):
        monkeypatch.setattr(settings.config, key, getattr(loaded, key))


@pytest.mark.parametrize(("saved", "expected"), [
    ({}, "dome"),
    ({"sky_projection": "pano"}, "dome"),
    ({"sky_projection": "zenith"}, "dome"),
    ({"sky_projection": "stereo"}, "stereo"),
    ({"sky_projection_version": 2, "sky_projection": "pano"}, "pano"),
])
def test_saved_or_first_run_projection(tmp_path, monkeypatch, saved, expected):
    load_profile(tmp_path, monkeypatch, saved)
    assert settings.config.pro_settings["sky_projection"] == expected


def wait_for(condition, seconds=10):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return
        QTest.qWait(25)
    assert condition()


def direction(chart, point):
    w, h = chart.width(), chart.height()
    coords = chart._screen_to_sky(point.x(), point.y(), w/2, h/2, chart._base_radius(w, h))
    assert coords is not None
    return coords["altitude"], coords["azimuth"]


def separation(a, b):
    al, az, bl, bz = map(radians, (*a, *b))
    dot = sin(al)*sin(bl) + cos(al)*cos(bl)*cos(az-bz)
    return degrees(acos(min(1., max(-1., dot))))


def mouse_move(chart, point, buttons=Qt.MouseButton.NoButton):
    event = QMouseEvent(QEvent.Type.MouseMove, QPointF(point),
                        QPointF(chart.mapToGlobal(point)), Qt.MouseButton.NoButton,
                        buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(chart, event)


@pytest.mark.parametrize("hardware", [False, True], ids=["software", "opengl"])
def test_real_dome_navigation_and_hit_target(tmp_path, monkeypatch, request, hardware):
    load_profile(tmp_path, monkeypatch, {"sky_projection": "pano", "gl_renderer": hardware})
    app = QApplication.instance() or QApplication([])
    if hardware and app.platformName() in ("offscreen", "minimal"):
        pytest.skip("The OpenGL interaction test needs a native display")
    from app.theme import Theme
    saved_palette = app.palette()
    saved_style = app.style().objectName()
    request.addfinalizer(lambda: app.setStyle(saved_style))
    request.addfinalizer(lambda: app.setPalette(saved_palette))
    app.setStyle("Fusion")
    Theme.apply_dark_palette(app)
    win = MainWindow()
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    win.resize(860, 620)
    win.show()
    view = win.stacked.currentWidget()
    chart = view.star_chart
    assert chart.projection() == view.projection_combo.currentData() == "dome"
    assert "球幕" in view.dome_btn.text() and view.dome_btn.isVisibleTo(win)
    assert win.width() == 860
    button_rect = QRect(view.dome_btn.mapTo(win, QPoint()), view.dome_btn.size())
    assert win.rect().contains(button_rect)

    # Selecting a map remains a deliberate, saved choice. The visible dome button takes us back.
    view.projection_combo.setCurrentIndex(view.projection_combo.findData("pano"))
    assert settings.Config().pro_settings["sky_projection"] == "pano"
    QTest.mouseClick(view.dome_btn, Qt.MouseButton.LeftButton)
    chart = view.star_chart
    assert chart.projection() == settings.Config().pro_settings["sky_projection"] == "dome"
    if hardware:
        if not getattr(chart, "uses_gpu_dome", False):
            pytest.skip("Native display has no hardware OpenGL renderer")
        wait_for(lambda: view.star_chart is not chart or chart.isValid())
        if view.star_chart is not chart:
            pytest.skip("Hardware OpenGL initialization failed on this display")
        assert "OpenGL" in view.dome_btn.toolTip()
    when = datetime(2026, 11, 24, 18, tzinfo=timezone.utc)
    chart.set_simulation_time(when)
    wait_for(lambda: view._scene.snapshot and view._scene.snapshot.observed_at == when)
    wait_for(lambda: not win.loading.isVisible())
    app.processEvents()
    assert win.grab().save(str(tmp_path / "dome-narrow.png"))
    assert any("M42" in item["name"] or "M042" in item["name"] for item in chart._hit_dsos), (
        "The Orion Nebula is visible from Beijing under the default naked-eye filters at this time"
    )
    center = chart.rect().center()
    start_look = direction(chart, center)
    near_edge = QPoint(chart.width()-3, chart.height()//2)
    mouse_move(chart, near_edge)
    QTest.qWait(180)
    assert direction(chart, center) == pytest.approx(start_look, abs=1e-8)
    drag_end = center + QPoint(105, -40)
    grabbed = direction(chart, center)
    QTest.mousePress(chart, Qt.MouseButton.LeftButton, pos=center)
    mouse_move(chart, drag_end, Qt.MouseButton.LeftButton)
    QTest.mouseRelease(chart, Qt.MouseButton.LeftButton, pos=drag_end)
    assert separation(grabbed, direction(chart, center)) > 3
    # A star field must rotate as a sphere. The original direction should remain under the grab.
    assert separation(grabbed, direction(chart, drag_end)) < 3
    sample = center + QPoint(chart.width()//5, 0)
    previous_span = separation(direction(chart, center), direction(chart, sample))
    wheel = QWheelEvent(QPointF(center), QPointF(chart.mapToGlobal(center)), QPoint(),
                        QPoint(0, 120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.ScrollUpdate, False)
    QApplication.sendEvent(chart, wheel)
    assert separation(direction(chart, center), direction(chart, sample)) < previous_span

    win.resize(1440, 900)
    wait_for(lambda: not chart._show_zoom_label)
    assert win.grab().save(str(tmp_path / "dome-wide.png"))
    stars = [s for s in chart._hit_stars if s.get("name") and s["mag"] < 4 and
             chart.rect().adjusted(20, 20, -20, -20).contains(QPoint(round(s["sx"]), round(s["sy"])))]
    assert stars, "The naked-eye sky must contain identifiable stars"
    star = min(stars, key=lambda s: s["mag"])
    point = QPoint(round(star["sx"]), round(star["sy"]))
    mouse_move(chart, point)
    assert chart._hovered_obj["name"] == star["name"]
    QTest.mouseClick(chart, Qt.MouseButton.LeftButton, pos=point)
    assert chart._selected_obj["name"] == star["name"]
    normal_show = BodyDetailPanel.show

    def show_detail(panel):
        panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        normal_show(panel)

    monkeypatch.setattr(BodyDetailPanel, "show", show_detail)
    lookups = []
    monkeypatch.setattr("app.widgets.body_detail_panel.run_in_background",
                        lambda fn, **callbacks: lookups.append(callbacks))
    QTest.mouseDClick(chart, Qt.MouseButton.LeftButton, pos=point)
    detail = win.findChild(BodyDetailPanel)
    assert detail is not None and detail._body["name"] == star["name"]
    flags = detail.windowFlags()
    assert flags & Qt.WindowType.WindowSystemMenuHint
    assert flags & Qt.WindowType.WindowCloseButtonHint
    assert not (flags & Qt.WindowType.FramelessWindowHint)
    for button in detail.findChildren(QAbstractButton):
        assert button.text().strip() not in {"×", "✕", "✖", "关闭"}

    QTest.keyClick(detail, Qt.Key.Key_Escape)
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(detail) and win.isVisible()
    QTest.mouseDClick(chart, Qt.MouseButton.LeftButton, pos=point)
    reopened = win.findChild(BodyDetailPanel)
    assert reopened is not None and reopened.isVisible()
    assert reopened.windowTitle() == star["name"]
    assert len(lookups) == 2
    lookups[0]["on_finished"]({"ok": True, "extract": "旧窗口的延迟结果"})
    lookups[1]["on_finished"]({"ok": True, "extract": "当前天体资料"})
    assert reopened._extract.text() == "当前天体资料"
    assert reopened.close()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(reopened) and win.isVisible()
    lookups[1]["on_error"](TimeoutError())
    win.close()
