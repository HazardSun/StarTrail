"""Model information must survive a click, an ADS-B refresh and a double-click."""
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import config
from app.widgets import body_detail_panel, sky_chart_mixin
from app.widgets.gl_hybrid_chart import GLHybridChart
from app.widgets.star_chart import StarChart
from tools.verify_info_panel_hint import RecordingPainter


@pytest.mark.parametrize("chart_class", [StarChart, GLHybridChart])
def test_click_resolves_exact_airframe_and_keeps_its_model(chart_class, monkeypatch):
    app = QApplication.instance() or QApplication([])
    config.mode = "professional"
    chart = chart_class()
    chart.resize(900, 700)
    callbacks = {}
    monkeypatch.setattr(sky_chart_mixin, "request_aircraft_identity",
                        lambda address, cb: callbacks.update({address: cb}))
    detail = Mock()
    monkeypatch.setattr(body_detail_panel, "BodyDetailPanel", detail)
    rows = [
        {"callsign": "SAME1", "icao": "111111", "azimuth": 100., "altitude": 45.},
        {"callsign": "SAME1", "icao": "222222", "azimuth": 230., "altitude": 30.},
    ]
    for row in rows:
        row.update(altitude_ft=30000., distance_km=15., lat=40., lon=116.)
    chart._aircraft = rows
    project = lambda alt, az, *args: QPointF(az, 200.)
    image = QImage(900, 700, QImage.Format.Format_ARGB32)
    with QPainter(image) as painter:
        if chart_class is GLHybridChart:
            monkeypatch.setattr(chart, "_hit_pt", project)
            chart._ov_ac(painter, 900, 700)
        else:
            monkeypatch.setattr(chart, "_sky_to_screen", project)
            chart._draw_aircraft(painter, 450, 350, 300)
    a, b = QPoint(100, 200), QPoint(230, 200)
    QTest.mouseClick(chart, Qt.MouseButton.LeftButton, pos=a)
    QTest.mouseClick(chart, Qt.MouseButton.LeftButton, pos=b)
    assert chart._selected_obj["identity_status"] == "loading"
    assert not chart._aircraft_warnings
    callbacks["111111"]({"aircraft_type": "B738", "identity_status": "ok"})
    assert "aircraft_type" not in chart._selected_obj
    callbacks["222222"]({"aircraft_model": "Boeing 777-36N(ER)", "aircraft_type": "B77W",
                         "identity_status": "ok", "registration": "TEST"})
    chart._scene.apply_network([], [dict(rows[1], model="", velocity_kmh=800.)])
    chart._scene.apply_network_to(chart)
    assert chart._selected_obj["velocity_kmh"] == 800.
    with QPainter(image) as painter:
        rec = RecordingPainter(painter)
        if chart_class is GLHybridChart:
            chart._ov_info(rec, 900, 700)
        else:
            chart._draw_info_panel(rec, 450, 350, 300)
    assert any("Boeing 777-36N(ER)" in line and "B77W" in line for line in rec.texts)
    QTest.mouseDClick(chart, Qt.MouseButton.LeftButton, pos=b)
    opened = detail.call_args.args[0]
    assert (opened["icao"], opened["aircraft_type"], opened["registration"]) == (
        "222222", "B77W", "TEST")
    chart._scene.apply_network([], [])
    chart._scene.apply_network_to(chart)
    assert chart._selected_obj is None
    chart.retire()
    app.processEvents()
