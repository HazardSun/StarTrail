# -*- coding: utf-8 -*-
"""2026-10-20 全量 bug 排查的回归断言。"""
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.api import adsb_api  # noqa: E402
from app.api.astronomy_api import sky  # noqa: E402
from app.config import config  # noqa: E402

_APP = None


def get_app():
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


class BestWindowPolarTest(unittest.TestCase):
    def test_polar_day_is_not_reported_as_good(self):
        with patch.object(sky, "_ensure_loaded", return_value=False), patch.object(config, "latitude", 80):
            result = sky.get_best_window(datetime(2026, 6, 21, 12))
        self.assertIn("没有天文黑夜", result["quality"])
        self.assertEqual(result["duration_hours"], 0.0)
        self.assertEqual(result["start"], "--:--")
        self.assertTrue(result["approximate"])

    def test_normal_day_window(self):
        with patch.object(sky, "_ensure_loaded", return_value=False):
            result = sky.get_best_window(datetime(2026, 10, 20, 12))
        self.assertTrue(result["approximate"])
        a, b = result["intervals"][0]
        self.assertGreater(b, a)
        self.assertAlmostEqual(result["duration_hours"], (b - a).total_seconds() / 3600, places=1)


class SunTimesPolarTest(unittest.TestCase):
    def test_arctic_returns_polar_flag(self):
        old_lat = config.latitude
        old_loaded = sky._ensure_loaded
        try:
            config.latitude = 90.0
            sky._ensure_loaded = lambda: False
            result = sky.get_sun_times(datetime(2026, 6, 21, 12, 0, 0))
            self.assertTrue(result.get("polar"))
            self.assertEqual(result["sunrise"], "--:--")
            self.assertEqual(result["sunset"], "--:--")
        finally:
            config.latitude = old_lat
            sky._ensure_loaded = old_loaded


class SunFallbackTest(unittest.TestCase):
    def test_fallback_accounts_for_longitude(self):
        old_lat, old_lon = config.latitude, config.longitude
        old_loaded = sky._ensure_loaded
        try:
            config.latitude, config.longitude = 43.8256, 87.6168
            sky._ensure_loaded = lambda: False
            r = sky.get_sun_times(datetime(2026, 6, 21, 12, 0))
            h, m = r["sunrise"].split(":")
            sunrise = int(h) + int(m) / 60.0
            # 乌鲁木齐的日出约 06:27；旧兜底固定 06:00（误差 > 25 分钟）
            self.assertAlmostEqual(sunrise, 6.45, delta=0.5)
        finally:
            config.latitude, config.longitude = old_lat, old_lon
            sky._ensure_loaded = old_loaded


class SunMoonTimesTest(unittest.TestCase):
    def setUp(self):
        self._lat = config.latitude
        self._lon = config.longitude
        if not sky._ensure_loaded():
            self.skipTest("本机没有可用星历")

    def tearDown(self):
        config.latitude = self._lat
        config.longitude = self._lon

    @staticmethod
    def _hm(text):
        h, m = text.split(":")
        return int(h) + int(m) / 60.0

    def test_beijing_sunrise_sunset_use_ephemeris(self):
        config.latitude, config.longitude = 39.9042, 116.4074
        r = sky.get_sun_times(datetime(2026, 6, 21, 12, 0))
        # 星历真值约 04:45 / 19:45；旧的近似兜底是 04:34 / 19:25
        self.assertAlmostEqual(self._hm(r["sunrise"]), 4.75, delta=0.15)
        self.assertAlmostEqual(self._hm(r["sunset"]), 19.75, delta=0.15)

    def test_urumqi_uses_longitude(self):
        config.latitude, config.longitude = 39.9042, 116.4074
        bj = sky.get_sun_times(datetime(2026, 6, 21, 12, 0))
        config.latitude, config.longitude = 43.8256, 87.6168
        ur = sky.get_sun_times(datetime(2026, 6, 21, 12, 0))
        # 乌鲁木齐与北京同用 UTC+8，但经度差约 29°，日出应晚 1.5h 以上
        self.assertGreater(self._hm(ur["sunrise"]) - self._hm(bj["sunrise"]), 1.5)
        self.assertGreater(self._hm(ur["sunset"]) - self._hm(bj["sunset"]), 1.5)

    def test_aware_utc_input_uses_local_day(self):
        config.latitude, config.longitude = 39.9042, 116.4074
        naive = sky.get_sun_times(datetime(2026, 6, 21, 12, 0))
        aware = sky.get_sun_times(datetime(2026, 6, 21, 4, 0, tzinfo=timezone.utc))
        self.assertEqual(naive["sunrise"], aware["sunrise"])
        self.assertEqual(naive["sunset"], aware["sunset"])

    def test_moonrise_moonset_are_real_events(self):
        config.latitude, config.longitude = 39.9042, 116.4074
        r = sky.get_moon_times(datetime(2026, 10, 20, 22, 0))
        self.assertNotIn("approximate", r)
        # 2026-10-20 22:00 月亮已在地平线上，故 22:00 之后下一个月落是 10-21 00:51，
        # 下一个月升是 10-21 14:57。
        self.assertEqual(r["moonrise"], "14:57")
        self.assertEqual(r["moonset"], "00:51")
        self.assertEqual(r["moonrise_date"], "10-21")
        self.assertEqual(r["moonset_date"], "10-21")
        self.assertFalse(r["no_event"])

    def test_polar_moon_does_not_fabricate(self):
        config.latitude, config.longitude = 90.0, 0.0
        r = sky.get_moon_times(datetime(2026, 6, 21, 12, 0))
        self.assertEqual(r["moonrise"], "--:--")
        self.assertTrue(r["no_event"])


class PlanetPositionsTest(unittest.TestCase):
    def test_planets_are_not_empty(self):
        if not sky._ensure_loaded():
            self.skipTest("本机没有可用星历")
        planets = sky.get_planet_positions(datetime(2026, 10, 20, 22, 0))
        self.assertTrue(planets, "星历可用时行星列表不能为空")
        names = {p["name"] for p in planets}
        self.assertIn("土星", names)
        for p in planets:
            self.assertGreaterEqual(p["altitude"], -5)
            self.assertLessEqual(p["altitude"], 90)
            self.assertGreaterEqual(p["azimuth"], 0)
            self.assertLess(p["azimuth"], 360)
            self.assertGreaterEqual(p["ra"], 0)
            self.assertLess(p["ra"], 24)
            self.assertGreaterEqual(p["dec"], -90)
            self.assertLessEqual(p["dec"], 90)


class AirlineLookupTest(unittest.TestCase):
    def test_known_icao(self):
        self.assertEqual(adsb_api._lookup_aircraft("KLM123")[0], "荷兰皇家航空")

    def test_two_char_exact(self):
        self.assertEqual(adsb_api._lookup_aircraft("CI123")[0], "中华航空")

    def test_unknown_prefix_is_not_guessed(self):
        # 旧实现 startswith 回退会把 KZZ 命中 KZR，错误显示为阿斯塔纳航空
        self.assertEqual(adsb_api._lookup_aircraft("KZZ123"), (None, None))

    def test_placeholder(self):
        self.assertEqual(adsb_api._lookup_aircraft("----"), (None, None))


class GLUniformTest(unittest.TestCase):
    def test_sets_float_by_location(self):
        import app.widgets.gl_hybrid_chart as glc

        calls = []
        orig = glc.GL.glUniform1f
        glc.GL.glUniform1f = lambda loc, value: calls.append((loc, value))

        class Prog:
            def uniformLocation(self, name):
                return 7

        try:
            glc._set_float_uniform(Prog(), b"uSunAltitude", -12.5)
        finally:
            glc.GL.glUniform1f = orig
        self.assertEqual(calls, [(7, -12.5)])

    def test_missing_uniform_is_skipped(self):
        import app.widgets.gl_hybrid_chart as glc

        calls = []
        orig = glc.GL.glUniform1f
        glc.GL.glUniform1f = lambda loc, value: calls.append((loc, value))

        class Prog:
            def uniformLocation(self, name):
                return -1

        try:
            glc._set_float_uniform(Prog(), b"uNope", 1.0)
        finally:
            glc.GL.glUniform1f = orig
        self.assertEqual(calls, [])

    def test_source_has_no_bytes_location_calls(self):
        src = Path(ROOT, "app", "widgets", "gl_hybrid_chart.py").read_text(encoding="utf-8")
        self.assertNotIn('setUniformValue(b"', src)


class AircraftParseTest(unittest.TestCase):
    def test_dirty_state_does_not_drop_valid_records(self):
        old_cache = adsb_api.AIRCRAFT_CACHE
        old_time = adsb_api.AIRCRAFT_CACHE_TIME
        old_get = adsb_api.cached_get
        valid = ["abc123", "TEST", "China", None, None,
                 116.5, 39.9, 10000.0, False, 200.0, 90.0, 0.0,
                 None, None, None, None, None]
        adsb_api.AIRCRAFT_CACHE = []
        adsb_api.AIRCRAFT_CACHE_TIME = 0
        adsb_api.cached_get = lambda *a, **k: {
            "states": [None, [1], "bad", {"x": 1}, valid, ["short"] * 12]}
        try:
            config.latitude, config.longitude = 39.9042, 116.4074
            out = adsb_api.fetch_aircraft(datetime(2026, 10, 20, 22, 0))
            self.assertEqual(len(out), 1)
            self.assertEqual(out[0]["callsign"], "TEST")
        finally:
            adsb_api.cached_get = old_get
            adsb_api.AIRCRAFT_CACHE = old_cache
            adsb_api.AIRCRAFT_CACHE_TIME = old_time


class SyntheticDataTest(unittest.TestCase):
    def setUp(self):
        get_app()
        from PySide6.QtGui import QImage, QPainter
        self._img = QImage(600, 500, QImage.Format.Format_ARGB32)
        self._painter = QPainter(self._img)
        from app.widgets.star_chart import StarChart
        self.chart = StarChart()
        self.chart.resize(600, 500)

    def tearDown(self):
        self._painter.end()
        self.chart.deleteLater()

    def test_fallback_satellites_are_marked(self):
        from app.api.astronomy_api import compute_satellites_bg
        if not sky._ensure_loaded():
            self.skipTest("星历不可用")
        result = compute_satellites_bg(({}, 39.9042, 116.4074, (2026, 10, 20, 22, 0, 0)))
        if not result:
            self.skipTest("无卫星目录")
        self.assertTrue(all(s.get("synthetic") for s in result))

    def test_chart_hides_synthetic_satellites(self):
        old_mode = config.mode
        config.mode = "professional"
        try:
            self.chart._satellites = [
                {"name": "FAKE", "synthetic": True, "altitude": 30, "azimuth": 180,
                 "mag": 1, "norad": 1},
                {"name": "REAL", "altitude": 30, "azimuth": 90, "mag": 1, "norad": 2},
            ]
            self.chart._hit_satellites_list.clear()
            self.chart._draw_satellites(self._painter, 300, 250, 200)
            names = [s["name"] for s in self.chart._hit_satellites_list]
            self.assertEqual(names, ["REAL"])
        finally:
            config.mode = old_mode

    def test_synthetic_planet_is_labeled(self):
        self.chart._planets = [{
            "name": "火星", "altitude": 30, "azimuth": 180,
            "magnitude": -1, "synthetic": True, "color": "#FF6B6B",
        }]
        self.chart._hit_planets.clear()
        self.chart._draw_planets(self._painter, 300, 250, 200)
        self.assertEqual(len(self.chart._hit_planets), 1)
        self.assertIn("模拟", self.chart._hit_planets[0]["name"])


class GLNavigationTest(unittest.TestCase):
    def setUp(self):
        get_app()
        try:
            from app.widgets.gl_hybrid_chart import GLHybridChart
        except Exception as e:
            self.skipTest(f"OpenGL 不可用: {e}")
        self.chart = GLHybridChart()
        self.chart.resize(900, 700)
        self.w, self.h = 900, 700
        self.chart._setup_view(self.w, self.h)

    def tearDown(self):
        if hasattr(self, "chart"):
            self.chart.deleteLater()

    def _center_error(self, alt, az):
        p = self.chart._w2s(alt, az, self.w, self.h)
        self.assertIsNotNone(p, f"目标 alt={alt} az={az} 不在视野内")
        return abs(p.x() - self.w / 2), abs(p.y() - self.h / 2)

    def test_default_view_center_is_above_horizon(self):
        dx, dy = self._center_error(30, 180)
        self.assertLess(dx, 1.0)
        self.assertLess(dy, 1.0)

    def test_guide_goto_centers_targets(self):
        for alt, az in [(45, 180), (10, 90), (63.3, 229.4), (80, 0), (85, 45)]:
            with self.subTest(alt=alt, az=az):
                self.chart.guide_goto(alt, az)
                self.chart._setup_view(self.w, self.h)
                dx, dy = self._center_error(alt, az)
                self.assertLess(dx, 2.0)
                self.assertLess(dy, 2.0)

    def test_arrow_directions(self):
        c = self.chart
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent

        c._rot_z = 0
        c.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Left,
                                  Qt.KeyboardModifier.NoModifier))
        self.assertGreater(c._rot_z, 0)   # 向左看
        c._rot_z = 0
        c.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right,
                                  Qt.KeyboardModifier.NoModifier))
        self.assertLess(c._rot_z, 0)


if __name__ == "__main__":
    unittest.main()
