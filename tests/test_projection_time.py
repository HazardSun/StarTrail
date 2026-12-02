# -*- coding: utf-8 -*-
"""投影几何 / 时间模拟 / 航空器标签避让的回归测试。"""
import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtCore import QPointF, Qt  # noqa: E402

from app.config import config  # noqa: E402
from app.core.time_utils import to_site  # noqa: E402
from app.widgets import sky_projection as sp  # noqa: E402
from app.widgets.star_chart import StarChart  # noqa: E402

_APP = None


def get_app():
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


CX, CY, R = 500.0, 400.0, 300.0


class ProjectionTest(unittest.TestCase):
    def setUp(self):
        get_app()

    def test_zenith_is_center_horizon_is_rim(self):
        for key in sp.CIRCULAR_KEYS:
            with self.subTest(key=key):
                z = sp.project(key, 90, 0, CX, CY, R)
                self.assertAlmostEqual(z.x(), CX, places=6)
                self.assertAlmostEqual(z.y(), CY, places=6)
                for az in (0, 90, 180, 270):
                    h = sp.project(key, 0, az, CX, CY, R)
                    self.assertAlmostEqual(
                        ((h.x() - CX) ** 2 + (h.y() - CY) ** 2) ** 0.5, R, places=6)
                mid = sp.project(key, 45, 0, CX, CY, R)
                self.assertLess(abs(mid.y() - CY), R)

    def test_old_inverted_mapping_is_gone(self):
        chart = StarChart()
        chart.set_projection("zenith")
        center = chart._screen_to_sky(CX, CY, CX, CY, R)
        rim = chart._screen_to_sky(CX, CY - R, CX, CY, R)
        self.assertGreater(center["altitude"], 89)
        self.assertAlmostEqual(rim["altitude"], 0, places=4)
        # alt=45 必须落在图心与地平圈之间，而不是反过来
        p45 = chart._sky_to_screen(45, 0, CX, CY, R)
        self.assertGreater(p45.y(), CY - R)
        self.assertLess(p45.y(), CY)
        chart.deleteLater()

    def test_roundtrip(self):
        for key in (*sp.CIRCULAR_KEYS, "pano"):
            with self.subTest(key=key):
                for alt in (0, 15, 45, 75, 89):
                    for az in (0, 37, 90, 180, 271, 359):
                        p = sp.project(key, alt, az, CX, CY, R)
                        q = sp.unproject(key, p.x(), p.y(), CX, CY, R)
                        self.assertIsNotNone(q)
                        self.assertAlmostEqual(q["altitude"], alt, places=4)
                        daz = ((q["azimuth"] - az + 180) % 360) - 180
                        self.assertAlmostEqual(daz, 0, places=4)

    def test_dome_rays_and_clipping_at_all_headings(self):
        for heading in (0, 179, 270, 359.7):
            for elevation in (-90, -45, 0, 25, 75, 90):
                camera = dict(look_alt=elevation, look_az=heading)
                self.assertIsNone(sp.project("dome", -elevation, heading + 180, CX, CY, R, **camera))
                for x, y in [(CX, CY), (20, 10), (910, 30), (110, 770), (940, 759)]:
                    sky = sp.unproject("dome", x, y, CX, CY, R, **camera)
                    pos = sp.project("dome", sky["altitude"], sky["azimuth"], CX, CY, R, **camera)
                    self.assertAlmostEqual(pos.x(), x, places=6)
                    self.assertAlmostEqual(pos.y(), y, places=6)

    def test_dome_horizon_and_grab_with_north_wrap(self):
        elevated = sp.project("dome", 0, 180, CX, CY, R, look_alt=25, look_az=180)
        level = sp.project("dome", 0, 180, CX, CY, R, look_alt=0, look_az=180)
        self.assertGreater(elevated.y(), CY)
        self.assertAlmostEqual(level.y(), CY)

        start, end = QPointF(CX + 24, CY + 36), QPointF(CX - 120, CY - 25)
        anchor = sp.unproject("dome", start.x(), start.y(), CX, CY, R, look_alt=25, look_az=358)
        pitch, heading = sp.drag_dome(anchor, 25, 358, start, end, CX, CY, R)
        self.assertTrue(0 < heading < 90)
        pos = sp.project("dome", anchor["altitude"], anchor["azimuth"], CX, CY, R,
                         look_alt=pitch, look_az=heading)
        self.assertAlmostEqual(pos.x(), end.x(), places=6)
        self.assertAlmostEqual(pos.y(), end.y(), places=6)

    def test_pano_layout(self):
        p = sp.project("pano", 0, 0, CX, CY, R)
        self.assertAlmostEqual(p.y(), CY + R / 2)
        self.assertAlmostEqual(p.x(), CX)
        p = sp.project("pano", 90, 0, CX, CY, R)
        self.assertAlmostEqual(p.y(), CY - R / 2)
        p = sp.project("pano", 0, 90, CX, CY, R)
        self.assertAlmostEqual(p.x(), CX + R / 2)

    def test_rings_monotonic(self):
        for key in sp.CIRCULAR_KEYS:
            radii = [sp.altitude_ring_radius(key, alt, R) for alt in (0, 15, 30, 60, 90)]
            self.assertEqual(radii, sorted(radii, reverse=True))
            self.assertAlmostEqual(radii[0], R)
            self.assertAlmostEqual(radii[-1], 0)


class TimeControlTest(unittest.TestCase):
    def setUp(self):
        get_app()
        self.chart = StarChart()
        self.refreshes = []
        self.chart._refresh_async = lambda dt: self.refreshes.append(dt)

    def tearDown(self):
        self.chart.deleteLater()

    def test_set_and_step(self):
        dt = datetime(2026, 10, 20, 22, 0, 0)
        self.chart.set_simulation_time(dt)
        dt = to_site(dt)
        self.assertTrue(self.chart.is_simulating())
        self.assertEqual(self.chart.current_time(), dt)
        self.assertEqual(self.refreshes[-1], dt)

        self.chart.step_time(-3600)
        self.assertEqual(self.chart.current_time(), dt - timedelta(hours=1))
        self.assertEqual(self.refreshes[-1], dt - timedelta(hours=1))

        self.chart.reset_time()
        self.assertFalse(self.chart.is_simulating())

    def test_speed_advances_on_tick(self):
        dt = to_site(datetime(2026, 10, 20, 22, 0, 0))
        self.chart.set_simulation_time(dt)
        self.chart._sim_speed = 60.0
        self.chart._sim_last_tick = time.monotonic() - 1.0
        self.chart._sim_last_refresh = time.monotonic()
        self.chart._tick()
        advanced = (self.chart.current_time() - dt).total_seconds()
        self.assertGreaterEqual(advanced, 59)
        self.assertLessEqual(advanced, 61)

        self.chart.pause_time()
        before = self.chart.current_time()
        self.chart._sim_last_tick = time.monotonic() - 1.0
        self.chart._tick()
        self.assertEqual(self.chart.current_time(), before)

    def test_signal_payload(self):
        seen = []
        self.chart.time_changed.connect(seen.append)
        self.chart.set_simulation_time(datetime(2026, 1, 1, 12, 0, 0))
        self.assertTrue(seen[-1]["simulating"])
        self.chart.reset_time()
        self.assertFalse(seen[-1]["simulating"])

    def test_utc_simulation_uses_observing_site_clock(self):
        from unittest.mock import patch

        utc = datetime(2026, 12, 31, 18, tzinfo=timezone.utc)
        with patch.object(config, "utc_offset_minutes", 480):
            self.chart.set_simulation_time(utc)
            local = self.chart.current_time()
            self.assertEqual(local.strftime("%Y-%m-%d %H:%M"), "2027-01-01 02:00")
            self.assertEqual(local.timestamp(), utc.timestamp())
            self.assertEqual(self.refreshes[-1].timestamp(), utc.timestamp())


class AircraftLabelTest(unittest.TestCase):
    def setUp(self):
        get_app()
        self.chart = StarChart()

    def tearDown(self):
        self.chart.deleteLater()

    def _paint(self, jobs):
        img = QImage(420, 300, QImage.Format.Format_ARGB32)
        painter = QPainter(img)
        try:
            return self.chart._draw_aircraft_labels(painter, jobs)
        finally:
            painter.end()

    def test_overlap_is_suppressed(self):
        jobs = [{
            "p": QPointF(150, 150), "r": 3, "callsign": f"CS{i}",
            "sub": "10000ft", "priority": 0, "dist": float(i),
        } for i in range(12)]
        drawn, suppressed = self._paint(jobs)
        self.assertEqual(drawn + suppressed, 12)
        self.assertGreater(suppressed, 0)
        self.assertLessEqual(drawn, 4)

    def test_selected_label_wins(self):
        jobs = [{
            "p": QPointF(150, 150), "r": 3, "callsign": f"CS{i}",
            "sub": "", "priority": 0, "dist": 100.0 + i,
        } for i in range(4)]
        jobs.append({
            "p": QPointF(150, 150), "r": 3, "callsign": "SELECTED",
            "sub": "", "priority": 2, "dist": 999.0,
        })
        drawn, suppressed = self._paint(jobs)
        self.assertEqual(drawn + suppressed, 5)
        self.assertGreaterEqual(drawn, 1)


class CameraPanelTest(unittest.TestCase):
    def setUp(self):
        get_app()
        from app.widgets.camera_sim import CameraPanel
        self._saved = dict(config.pro_settings)
        self.panel = CameraPanel()

    def tearDown(self):
        config.pro_settings.clear()
        config.pro_settings.update(self._saved)
        self.panel.deleteLater()

    def test_eyepiece_math(self):
        self.panel.mode_combo.setCurrentIndex(1)
        self.panel.aperture.setValue(200)
        self.panel.scope_focal.setValue(1200)
        self.panel.ep_focal.setValue(25.0)
        self.panel.ep_afov.setValue(68.0)
        self.panel.barlow_combo.setCurrentIndex(0)
        p = self.panel.current_params()
        self.assertTrue(p["circular"])
        self.assertAlmostEqual(p["magnification"], 48.0, places=3)
        self.assertAlmostEqual(p["fov_h_deg"], 68.0 / 48.0, places=3)
        self.assertAlmostEqual(p["exit_pupil_mm"], 200.0 / 48.0, places=3)

    def test_barlow_doubles_magnification(self):
        self.panel.mode_combo.setCurrentIndex(1)
        self.panel.scope_focal.setValue(1200)
        self.panel.ep_focal.setValue(25.0)
        self.panel.ep_afov.setValue(68.0)
        self.panel.barlow_combo.setCurrentIndex(1)  # 2×
        p = self.panel.current_params()
        self.assertAlmostEqual(p["magnification"], 96.0, places=3)
        self.assertAlmostEqual(p["fov_h_deg"], 68.0 / 96.0, places=3)

    def test_sensor_mode_rectangular(self):
        self.panel.mode_combo.setCurrentIndex(0)
        self.panel.sensor_w.setValue(36.0)
        self.panel.focal.setValue(50)
        p = self.panel.current_params()
        self.assertFalse(p["circular"])
        self.assertAlmostEqual(p["fov_h_deg"], 39.6, delta=0.2)


class KeyboardNavigationTest(unittest.TestCase):
    def setUp(self):
        get_app()
        self.chart = StarChart()
        self.chart.resize(800, 600)

    def tearDown(self):
        self.chart.deleteLater()

    def test_arrow_keys_pan(self):
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtCore import QEvent
        before = QPointF(self.chart._view_offset)
        self.chart.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier))
        self.assertGreater(self.chart._view_offset.x(), before.x())
        self.chart.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier))
        self.assertGreater(self.chart._view_offset.y(), before.y())

    def test_view_center_valid(self):
        c = self.chart.view_center()
        self.assertIsNotNone(c)
        self.assertGreaterEqual(c["altitude"], -90)
        self.assertLessEqual(c["altitude"], 90)
        self.assertGreaterEqual(c["azimuth"], 0)
        self.assertLess(c["azimuth"], 360)


class RenderSmokeTest(unittest.TestCase):
    def setUp(self):
        get_app()
        self._old_mode = config.mode
        config.mode = "beginner"
        self.chart = StarChart()
        self.chart.resize(700, 560)
        self.chart.refresh = lambda: None
        self.chart._refresh_async = lambda dt: None
        self.chart.show()
        get_app().processEvents()

    def tearDown(self):
        config.mode = self._old_mode
        self.chart.deleteLater()

    def test_all_projections_render(self):
        for key in sp.PROJECTION_KEYS:
            with self.subTest(key=key):
                self.chart.set_projection(key)
                pix = self.chart.grab()
                self.assertFalse(pix.isNull())
                self.assertEqual(pix.deviceIndependentSize().toSize(), self.chart.size())

    def test_circular_eyepiece_fov_render(self):
        self.chart.set_camera_fov({
            "fov_h_deg": 1.42, "fov_v_deg": 1.42, "show": True,
            "circular": True, "magnification": 48, "exit_pupil_mm": 4.2,
        })
        pix = self.chart.grab()
        self.assertFalse(pix.isNull())


if __name__ == "__main__":
    unittest.main()
