import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.widgets.gl_hybrid_chart import GLHybridChart
from app.widgets.star_chart import StarChart
from app.widgets.sky_chart_mixin import SkyChartMixin


def test_reclick_deselects_the_same_object_after_panning_or_relabeling():
    chart = SkyChartMixin()
    chart._selected_obj = None
    first = {"type": "dso", "id": "M031", "name": "仙女座星系", "sx": 20, "sy": 350}
    chart._toggle_selection(first)
    chart._toggle_selection(dict(first, name="M031 (NGC 224)", sx=380, sy=460))
    assert chart._selected_obj is None
    star = {"type": "star", "ra": 15, "dec": 20, "name": "", "sx": 20, "sy": 25}
    chart._toggle_selection(star)
    different = dict(star, ra=18, sx=60)
    chart._toggle_selection(different)
    assert chart._selected_obj is different


@pytest.mark.parametrize("projection", ["dome", "zenith", "pano", "gl"])
def test_only_left_drag_steers_the_chart(projection):
    app = QApplication.instance() or QApplication([])
    chart = GLHybridChart() if projection == "gl" else StarChart()
    chart.resize(800, 600)
    if projection != "gl":
        chart.set_projection(projection)
    chart.set_look_direction(40, 180)
    start = chart.view_center()
    left, right, none = Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton, Qt.MouseButton.NoButton

    def send(kind, x, y, button=none, buttons=none):
        pos = QPointF(x, y)
        event = QMouseEvent(kind, pos, pos, button, buttons, Qt.KeyboardModifier.NoModifier)
        app.sendEvent(chart, event)

    move, press, release = QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease
    try:
        for x, y in ((2, 300), (798, 300), (400, 2), (400, 598)):
            send(move, x, y)
            QTest.qWait(85)
            assert chart.view_center() == start

        send(press, 180, 200, right, right)
        send(move, 260, 240, buttons=right)
        send(release, 260, 240, right)
        assert chart.view_center() == start

        send(press, 180, 200, left, left)
        send(move, 300, 240, buttons=left)
        dragged = chart.view_center()
        assert dragged != start
        send(release, 300, 240, left)
        send(move, 798, 598)
        QTest.qWait(100)
        assert chart.view_center() == dragged

        # A release outside the window may never be delivered to the widget.
        send(press, 180, 200, left, left)
        send(move, 2, 2)
        QTest.qWait(100)
        assert chart.view_center() == dragged
    finally:
        chart.close()


def test_moving_raster_camera_bypasses_pixmap_until_it_rests(monkeypatch):
    app = QApplication.instance() or QApplication([])
    chart = StarChart()
    chart.resize(800, 600)
    chart.set_projection("dome", refresh=False)
    chart.grab()
    initial_buffer = chart._static_pixmap
    builds = []
    rebuild = chart._build_static_pixmap

    def count_build():
        builds.append(chart.view_center())
        return rebuild()

    monkeypatch.setattr(chart, "_build_static_pixmap", count_build)
    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton

    def send(kind, x, button, buttons):
        p = QPointF(x, 200)
        app.sendEvent(chart, QMouseEvent(kind, p, p, button, buttons, Qt.KeyboardModifier.NoModifier))

    send(QEvent.Type.MouseButtonPress, 180, left, left)
    for x in (200, 250, 310):
        send(QEvent.Type.MouseMove, x, none, left)
        chart.grab()
    assert not builds
    send(QEvent.Type.MouseButtonRelease, 310, left, none)
    chart.grab()
    chart.grab()
    assert builds == [chart.view_center()]
    assert chart._static_pixmap is initial_buffer
