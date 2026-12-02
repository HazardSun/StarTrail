# -*- coding: utf-8 -*-
"""功能补齐回归测试：数据单位、详情面板统计、GL 图层与渲染设置。"""
import json
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.config import config  # noqa: E402
from app.widgets.body_detail_panel import body_stat_items  # noqa: E402
from app.widgets.star_chart import StarChart  # noqa: E402

_APP = None


def get_app():
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


class DistanceDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hyg = json.loads((Path(ROOT) / "data" / "hyg_stars.json").read_text(encoding="utf-8"))
        cls.dso = json.loads((Path(ROOT) / "data" / "dso_catalog.json").read_text(encoding="utf-8"))

    def test_sirius_distance_is_light_years(self):
        row = next(r for r in self.hyg if r.get("e") == "Sirius")
        # 天狼星 8.6 ly；旧数据把 2.64 pc 直接当 ly，会显示 2.64 ly
        self.assertAlmostEqual(row["d"], 8.6, delta=0.3)

    def test_vega_distance_is_light_years(self):
        row = next(r for r in self.hyg if r.get("e") == "Vega")
        self.assertAlmostEqual(row["d"], 25.0, delta=0.4)

    def test_smc_is_not_hubble_flow_distance(self):
        obj = next(r for r in self.dso if r.get("id") == "NGC0292")
        # 红移估算曾给出 678.9 万 ly；实际约 20 万 ly
        self.assertAlmostEqual(obj["dist_ly"], 200000, delta=20000)


class BodyStatItemsTest(unittest.TestCase):
    def test_star_ra_is_degrees(self):
        items = dict(body_stat_items({
            "type": "star", "altitude": 30, "azimuth": 120, "mag": 1.2,
            "ra": 270.0, "dec": 20.0, "dist_ly": 25.0,
        }))
        self.assertEqual(items["赤经/赤纬"], "18.00h / +20.0°")
        self.assertEqual(items["距离"], "25.0 ly")

    def test_planet_ra_is_hours(self):
        items = dict(body_stat_items({
            "type": "planet", "altitude": 30, "azimuth": 120,
            "ra": 18.0, "dec": -5.0, "distance_au": 1.5,
        }))
        self.assertEqual(items["赤经/赤纬"], "18.00h / -5.0°")
        self.assertEqual(items["距离"], "1.50 AU")

    def test_dso_kly_and_ra_degrees(self):
        items = dict(body_stat_items({
            "type": "dso", "altitude": 40, "azimuth": 180, "mag": 8.0,
            "ra": 15.0, "dec": 41.0, "dist_ly": 2500000,
        }))
        self.assertEqual(items["赤经/赤纬"], "1.00h / +41.0°")
        self.assertEqual(items["距离"], "2500.0 kly")


class BelowHorizonTest(unittest.TestCase):
    def setUp(self):
        get_app()
        self.chart = StarChart()
        self.chart.resize(600, 500)
        self.img = QImage(600, 500, QImage.Format.Format_ARGB32)
        self.painter = QPainter(self.img)

    def tearDown(self):
        self.painter.end()
        self.chart.deleteLater()

    def test_planets_below_horizon_are_hidden(self):
        self.chart._planets = [{
            "name": "测试星", "altitude": -2.0, "azimuth": 180.0,
            "magnitude": 0.0, "color": "#FFFFFF",
        }]
        self.chart._hit_planets.clear()
        self.chart._draw_planets(self.painter, 300, 250, 200)
        self.assertEqual(self.chart._hit_planets, [])

    def test_dome_planet_disc_glow_and_hit_share_a_center_at_display_scales(self):
        self.chart._projection = "dome"
        self.chart._dome_alt, self.chart._dome_az = 40, 180
        self.chart._planets = [{"name": "Jupiter", "altitude": 40, "azimuth": 180,
                                "magnitude": -1, "color": "#FDA150"}]
        for dpr in (1.0, 1.5, 2.0):
            with self.subTest(dpr=dpr):
                image = QImage(round(600 * dpr), round(500 * dpr), QImage.Format.Format_ARGB32_Premultiplied)
                image.setDevicePixelRatio(dpr)
                image.fill(Qt.GlobalColor.transparent)
                painter = QPainter(image)
                try:
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    self.chart._hit_planets.clear()
                    self.chart._dome_labels.clear()
                    self.chart._draw_planets(painter, 300, 250, 200)
                finally:
                    painter.end()
                hit, = self.chart._hit_planets
                self.assertAlmostEqual(hit["sx"], 300)
                self.assertAlmostEqual(hit["sy"], 250)
                self.assertEqual(self.chart._dome_labels[0][3], "Jupiter")
                center = image.pixelColor(round(300 * dpr), round(250 * dpr))
                self.assertEqual(center.alpha(), 255)
                self.assertAlmostEqual(center.red(), 253, delta=1)
                # A bright planet has a 5 px disc, 8 px cross and 20 px halo.
                arm = image.pixelColor(round(306 * dpr), round(250 * dpr))
                halo = image.pixelColor(round(315 * dpr), round(250 * dpr))
                self.assertGreater(arm.alpha(), halo.alpha())
                self.assertAlmostEqual(halo.alpha(), 58, delta=2)
                self.assertEqual(image.pixelColor(round(322 * dpr), round(250 * dpr)).alpha(), 0)

    def test_sun_below_horizon_is_hidden(self):
        self.chart._sun = {"altitude": -2.0, "azimuth": 180.0, "ra": 12.0, "dec": -10.0}
        self.chart._hit_suns.clear()
        self.chart._draw_sun(self.painter, 300, 250, 200)
        self.assertEqual(self.chart._hit_suns, [])

    def test_static_star_scene_pixmap_cache(self):
        self.chart._stars = []
        self.chart._const_lines = {}
        self.chart.invalidate_static_cache()
        pm = self.chart._build_static_pixmap()
        self.assertFalse(pm.isNull())
        self.assertTrue(self.chart._static_cache_hit())
        self.chart.set_show("stars", True)
        self.assertFalse(self.chart._static_cache_hit())

    def test_constellation_geometry_is_cached(self):
        self.chart._const_lines = {"测试座": [(0.0, 0.0, 30.0, 10.0)]}
        self.chart._draw_constellation_lines(self.painter, 300, 250, 200)
        path1 = self.chart._const_path_cache[1]
        self.chart._draw_constellation_lines(self.painter, 300, 250, 200)
        self.assertIs(self.chart._const_path_cache[1], path1)


class ForecastPrecipFactorTest(unittest.TestCase):
    def test_forecast_pop_is_used_by_score(self):
        import time
        import unittest.mock as mock
        get_app()
        from app.views.forecast_view import ForecastView, _weather_key
        from app.api.astronomy_api import sky
        views = []
        with mock.patch.object(sky, "get_sun_position",
                               lambda dt=None: {"altitude": -30.0, "azimuth": 120.0}), \
             mock.patch.object(sky, "get_moon_position",
                               lambda dt=None: {"altitude": 40.0, "azimuth": 200.0}):
            view = ForecastView()
            views.append(view)
            view._cached_moon_phase = {"phase": 0.5, "name": "满月", "illumination": "100%"}
            view._forecast_cache = {"list": [
                {"dt": int(time.time()) + 3600, "pop": 0.8},
            ]}
            view._forecast_cache_key = _weather_key()
            view._apply_weather({
                "weather": [{"main": "Clear", "description": "晴", "icon": "01d"}],
                "main": {"temp": 12.0, "feels_like": 10.0, "pressure": 1018, "humidity": 50},
                "visibility": 10000,
                "wind": {"speed": 2.0, "deg": 180},
                "clouds": {"all": 10},
            }, aqi={})
        # 未来 24h pop=0.8 应触发降水扣分（旧实现只读实况 rain/snow，会是 -0）
        self.assertEqual(view._breakdown_widgets["降水"]["deduct"].text(), "-30")
        for v in views:
            v.deleteLater()


class NetworkLatencyTest(unittest.TestCase):
    def test_successful_get_records_latency(self):
        from app.api import client as client_mod
        from app.api import system_monitor
        seen = []
        old = system_monitor.record_api_latency
        system_monitor.record_api_latency = lambda ms: seen.append(ms)
        try:
            class Resp:
                status_code = 200
                def json(self):
                    return {"ok": True}
            class FakeSession:
                proxies = {}
                def get(self, url, params=None, timeout=15, headers=None):
                    return Resp()
            data = client_mod._request_get("https://example.com/api", None, 1, None, FakeSession())
        finally:
            system_monitor.record_api_latency = old
        self.assertEqual(data, {"ok": True})
        self.assertTrue(seen)
        self.assertGreaterEqual(seen[-1], 0)


class SatellitePositionTest(unittest.TestCase):
    # 2026-10-20 左右的 ISS TLE（公开数据）；用于验证地心 observer 修复。
    TLE = ("ISS (ZARYA)",
           "1 25544U 98067A   26293.66080995  .00008635  00000+0  16489-3 0  9997",
           "2 25544  51.6326  39.1774 0006750 287.9320  72.0932 15.48959761591200")

    def setUp(self):
        from app.api import astronomy_api as ast
        self.ast = ast
        self.sky = ast.sky
        if not self.sky._ensure_loaded():
            self.skipTest("本机没有可用星历")
        self._orig_fetch = self.sky._fetch_tle
        self.sky._fetch_tle = lambda: {25544: self.TLE}
        self.sky._pass_cache = {}

    def tearDown(self):
        self.sky._fetch_tle = self._orig_fetch

    def test_catalog_has_no_mislabeled_starlink(self):
        ids = {row[0]: row[1] for row in self.sky.SATELLITE_CATALOG}
        self.assertNotIn(54222, ids)
        self.assertNotIn(54223, ids)
        self.assertIn(25994, ids)
        self.assertIn("Terra", ids[25994])

    def test_real_satellite_position_is_not_synthetic(self):
        sats = self.sky.get_satellite_positions(datetime(2026, 10, 21, 22, 0, 0))
        iss = next(s for s in sats if s["norad"] == 25544)
        self.assertFalse(iss.get("synthetic"))
        self.assertGreaterEqual(float(iss["altitude"]), -90)
        self.assertLessEqual(float(iss["altitude"]), 90)
        self.assertGreater(float(iss["distance_km"]), 300)

    def test_iss_passes_are_computed(self):
        # 旧实现 sat - (earth + latlon) 会抛 center 不匹配，被 except 吞掉后
        # 永远返回 []；这里必须能算出至少一次 24h 内的过境。
        passes = self.sky.predict_satellite_passes(25544, datetime(2026, 10, 21, 22, 0, 0))
        self.assertTrue(passes)
        for p in passes:
            self.assertIn("start", p)
            self.assertIn("peak", p)
            self.assertIn("end", p)
            self.assertIsInstance(p["max_alt"], float)


class MoonPhaseEventsTest(unittest.TestCase):
    def test_precise_phases_are_cached_for_background_use(self):
        from app.api.astronomy_api import sky
        if not sky._ensure_loaded():
            self.skipTest("本机没有可用星历")
        if hasattr(sky, "_moon_event_cache"):
            sky._moon_event_cache.pop(2026, None)
        precise = sky.precompute_moon_phases(2026)
        self.assertGreaterEqual(len(precise), 24)
        self.assertTrue(all(e["date"].startswith("2026") for e in precise))
        self.assertTrue(all("新月" in e["title"] or "满月" in e["title"] for e in precise))
        self.assertIs(sky._moon_event_cache[2026], precise)


class SolarTermsTest(unittest.TestCase):
    def test_2026_terms_are_real_crossings(self):
        from app.api.astronomy_api import get_solar_terms
        terms = get_solar_terms(2026)
        self.assertEqual(len(terms), 24)
        dates = {name: d for d, name, _ in terms}
        # 2026 立春实际在 2 月 4 日（北京时间），旧表固定 2 月 3 日
        self.assertIn(dates["立春"], ("2026-02-03", "2026-02-04"))
        self.assertEqual(dates["春分"], "2026-03-20")
        self.assertEqual(dates["夏至"], "2026-06-21")
        self.assertEqual(dates["冬至"], "2026-12-22")
        self.assertEqual(terms, sorted(terms))


class HourlyForecastCacheTest(unittest.TestCase):
    def test_repeated_calls_use_cache(self):
        from app.api import client as client_mod
        from app.api import stargazing_forecast as sf
        sf._HOURLY_CACHE.clear()
        calls = []

        class Resp:
            status_code = 200
            def json(self):
                h = {"time": ["2026-10-21T22:00"]}
                for key in sf.HOURLY_FIELDS:
                    h[key] = [1.0]
                return {"hourly": h}

        class FakeSession:
            def get(self, *a, **k):
                calls.append(1)
                return Resp()

        old = client_mod.get_session
        client_mod.get_session = lambda: FakeSession()
        try:
            a = sf.get_hourly_forecast(39.9, 116.4, 24)
            b = sf.get_hourly_forecast(39.9, 116.4, 24)
        finally:
            client_mod.get_session = old
            sf._HOURLY_CACHE.clear()
        self.assertEqual(len(a), 1)
        self.assertEqual(len(b), 1)
        self.assertEqual(len(calls), 1)


class DevicePointingTest(unittest.TestCase):
    def test_parse_pointing_line_forms(self):
        from app.api.device_pointing import parse_pointing_line
        self.assertEqual(parse_pointing_line("45.2,180.0"), (45.2, 180.0))
        self.assertEqual(parse_pointing_line("alt=45.2 az=180.0"), (45.2, 180.0))
        self.assertEqual(parse_pointing_line('{"alt": 45.2, "az": 180.0}'), (45.2, 180.0))
        self.assertEqual(parse_pointing_line("10,-10"), (10.0, 350.0))
        self.assertIsNone(parse_pointing_line("120,10"))
        self.assertIsNone(parse_pointing_line("no data"))

    def test_2d_look_direction_centers_target(self):
        get_app()
        from app.widgets.star_chart import StarChart
        chart = StarChart()
        chart.resize(800, 600)
        chart.set_look_direction(45.0, 180.0)
        center = chart.view_center()
        self.assertIsNotNone(center)
        self.assertAlmostEqual(center["altitude"], 45.0, delta=1.0)
        self.assertAlmostEqual(center["azimuth"], 180.0, delta=1.0)
        chart.deleteLater()

    def test_gl_look_direction_centers_target(self):
        get_app()
        try:
            from app.widgets.gl_hybrid_chart import GLHybridChart
        except Exception as e:
            self.skipTest(f"OpenGL 不可用: {e}")
        chart = GLHybridChart()
        chart.resize(900, 700)
        chart._setup_view(900, 700)
        chart.set_look_direction(45.0, 180.0)
        chart._setup_view(900, 700)
        p = chart._w2s(45.0, 180.0, 900, 700)
        self.assertIsNotNone(p)
        self.assertLess(abs(p.x() - 450), 2)
        self.assertLess(abs(p.y() - 350), 2)
        chart.deleteLater()


class SharedSceneTest(unittest.TestCase):
    def test_renderers_share_one_scene_snapshot(self):
        import unittest.mock as mock
        get_app()
        from app.widgets.sky_scene import SkyScene
        from app.widgets.star_chart import StarChart
        from app.api import astronomy_api as ast
        scene = SkyScene()
        chart = StarChart(scene=scene)
        self.assertIs(chart._scene, scene)
        try:
            from app.widgets.gl_hybrid_chart import GLHybridChart
            gl = GLHybridChart(scene=scene)
            self.assertIs(gl._scene, scene)
            gl.deleteLater()
        except Exception:
            pass
        with mock.patch.object(ast.sky, "get_bright_stars_altaz",
                               lambda *a, **k: [{"name": "测试星"}]),              mock.patch.object(ast.sky, "get_planet_positions", lambda *a, **k: []),              mock.patch.object(ast.sky, "get_sun_position", lambda *a, **k: {"altitude": -10}),              mock.patch.object(ast.sky, "get_moon_position", lambda *a, **k: {"altitude": 20}),              mock.patch.object(ast.sky, "get_constellation_lines", lambda *a, **k: {}),              mock.patch.object(ast.sky, "get_dso_list", lambda *a, **k: []),              mock.patch.object(ast.sky, "get_dso_visibility", lambda *a, **k: []),              mock.patch.object(ast.sky, "get_minor_bodies", lambda *a, **k: []):
            snap = scene.compute(__import__("datetime").datetime.now(),
                                 ast.DEVICE_CONFIGS[0], False)
        self.assertEqual(snap.stars[0]["name"], "测试星")
        scene.apply(snap)
        scene.apply_to(chart)
        self.assertEqual(chart._stars[0]["name"], "测试星")
        chart.deleteLater()


class StarSelectionTest(unittest.TestCase):
    """换用更大设备时，肉眼可见的亮星不能消失。"""

    def test_larger_devices_are_supersets_of_naked_eye(self):
        from app.api.astronomy_api import _stars_for_limit
        base = _stars_for_limit(5.5, device_name="肉眼")
        base_ids = {id(r) for r in base}
        base_max_mag = max(r.get("m", 99) for r in base)
        self.assertEqual(len(base_ids), len(base))

        for name, mag_limit in (("双筒望远镜", 9.0), ("小型望远镜", 12.0),
                                ("大型望远镜", 99.0), ("相机/目镜", 99.0)):
            rows = _stars_for_limit(mag_limit, device_name=name)
            ids = {id(r) for r in rows}
            self.assertEqual(len(ids), len(rows), f"{name} 出现重复恒星")
            self.assertLessEqual(base_ids, ids, f"{name} 丢失了肉眼亮星")
            self.assertGreater(len(rows), len(base), f"{name} 没有新增恒星")
            self.assertGreater(max(r.get("m", 99) for r in rows), base_max_mag,
                               f"{name} 没有加入更暗的恒星")

    def test_no_star_disappears_when_switching_up(self):
        from app.api.astronomy_api import _stars_for_limit
        tiers = [("肉眼", 5.5), ("双筒望远镜", 9.0),
                 ("小型望远镜", 12.0), ("大型望远镜", 99.0), ("相机/目镜", 99.0)]
        prev = set()
        for name, mag_limit in tiers:
            cur = {id(r) for r in _stars_for_limit(mag_limit, device_name=name)}
            self.assertLessEqual(prev, cur, f"切到 {name} 时有恒星消失")
            prev = cur

    def test_camera_uses_large_catalog_quota(self):
        from app.api.astronomy_api import _stars_for_limit
        rows = _stars_for_limit(99.0, device_name="相机/目镜")
        self.assertEqual(len(rows), 1200)
        self.assertGreater(max(r.get("m", 99) for r in rows), 5.5)


class SettingsManualCoordsTest(unittest.TestCase):
    def test_manual_lat_lon_is_applied_and_saved(self):
        get_app()
        from app.views.settings_view import SettingsView
        old = (config.latitude, config.longitude, config.city_name, config.save)
        config.save = lambda *a, **k: None
        try:
            view = SettingsView()
            view.lat_spin.setValue(-33.8688)
            view.lon_spin.setValue(151.2093)
            view._apply_manual_coords()
            self.assertAlmostEqual(config.latitude, -33.8688, places=4)
            self.assertAlmostEqual(config.longitude, 151.2093, places=4)
            self.assertEqual(config.city_name, "自定义位置")
            self.assertIn("已应用自定义坐标", view.locate_status.text())
            view.deleteLater()
        finally:
            config.latitude, config.longitude, config.city_name, config.save = old


class GLMatrixUniformTest(unittest.TestCase):
    def test_gl_state_is_reapplied_each_frame(self):
        import app.widgets.gl_hybrid_chart as glc
        enabled, disabled, blends = [], [], []
        oe, od, ob = glc.GL.glEnable, glc.GL.glDisable, glc.GL.glBlendFunc
        og, oge = glc.GL.glGetString, glc.GL.glGetError
        glc.GL.glEnable = lambda cap: enabled.append(cap)
        glc.GL.glDisable = lambda cap: disabled.append(cap)
        glc.GL.glBlendFunc = lambda src, dst: blends.append((src, dst))
        glc.GL.glGetString = lambda name: b"4.6.0 Compatibility Profile Context"
        glc.GL.glGetError = lambda: 0
        try:
            glc.GLHybridChart._prepare_gl_state(None)
        finally:
            glc.GL.glEnable, glc.GL.glDisable, glc.GL.glBlendFunc = oe, od, ob
            glc.GL.glGetString, glc.GL.glGetError = og, oge
        self.assertIn(glc.GL.GL_PROGRAM_POINT_SIZE, enabled)
        self.assertIn(glc.GL.GL_BLEND, enabled)
        self.assertIn(glc.GL.GL_DEPTH_TEST, enabled)
        # 兼容模式必须开启 GL_POINT_SPRITE，gl_PointCoord 才有定义
        if hasattr(glc.GL, "GL_POINT_SPRITE"):
            self.assertIn(glc.GL.GL_POINT_SPRITE, enabled)
        self.assertTrue(blends)

    def test_tuple_matrix_data_is_uploaded(self):
        import numpy as np
        import app.widgets.gl_hybrid_chart as glc
        from PySide6.QtGui import QMatrix4x4
        calls = []
        orig = glc.GL.glUniformMatrix4fv
        glc.GL.glUniformMatrix4fv = (
            lambda loc, count, transpose, value:
            calls.append((loc, count, transpose, np.asarray(value).ravel()))
        )
        try:
            class Prog:
                def uniformLocation(self, name):
                    return 5
            m = QMatrix4x4()
            m.perspective(90, 1.3, 0.1, 100)
            glc._set_mat4_uniform(Prog(), b"uProjection", m)
        finally:
            glc.GL.glUniformMatrix4fv = orig
        self.assertEqual(calls[0][0], 5)
        self.assertEqual(calls[0][1], 1)
        self.assertEqual(len(calls[0][3]), 16)
        # 透视矩阵首元素应约为 1/tan(45°)，不是单位矩阵的 1.0
        self.assertAlmostEqual(float(calls[0][3][0]), 0.769, places=2)


class GLSkyboxGeometryTest(unittest.TestCase):
    """立方体天空盒在部分视角会留下整块黑洞，改用全屏三角形。"""

    def test_shader_uses_fullscreen_triangle(self):
        from app.widgets import gl_shaders
        src = gl_shaders.SKYBOX_VERTEX_SHADER
        self.assertIn("layout(location = 0) in vec2 aPos", src)
        self.assertIn("uInvViewProj", src)
        self.assertNotIn("gl_Position = pos.xyww", src)
        self.assertIn("in vec3 vDir", gl_shaders.SKYBOX_FRAGMENT_SHADER)

    def test_draw_uses_three_vertices_and_no_depth_test(self):
        import app.widgets.gl_hybrid_chart as glc
        from PySide6.QtGui import QMatrix4x4

        class Prog:
            def bind(self):
                pass

            def release(self):
                pass

            def uniformLocation(self, name):
                return -1

        class Vao:
            def bind(self):
                pass

            def release(self):
                pass

        class Fake:
            _skp = Prog()
            _skvao = Vao()
            _proj = QMatrix4x4()
            _view = QMatrix4x4()
            _sun = {"altitude": -20.0}

        calls = []
        oe, od = glc.GL.glEnable, glc.GL.glDisable
        om, oa = glc.GL.glDepthMask, glc.GL.glDrawArrays
        glc.GL.glEnable = lambda cap: calls.append(("enable", cap))
        glc.GL.glDisable = lambda cap: calls.append(("disable", cap))
        glc.GL.glDepthMask = lambda flag: calls.append(("depthmask", flag))
        glc.GL.glDrawArrays = lambda mode, first, count: calls.append(("draw", mode, count))
        try:
            glc.GLHybridChart._draw_skybox(Fake())
        finally:
            glc.GL.glEnable, glc.GL.glDisable = oe, od
            glc.GL.glDepthMask, glc.GL.glDrawArrays = om, oa

        self.assertIn(("disable", glc.GL.GL_DEPTH_TEST), calls)
        self.assertIn(("draw", glc.GL.GL_TRIANGLES, 3), calls)
        # 画完后必须恢复深度测试，恒星仍按深度绘制
        self.assertGreater(calls.index(("enable", glc.GL.GL_DEPTH_TEST)),
                           calls.index(("draw", glc.GL.GL_TRIANGLES, 3)))


class AutoRefreshSettingTest(unittest.TestCase):
    def test_interval_follows_setting(self):
        old = config.pro_settings.get("auto_refresh")
        try:
            config.pro_settings["auto_refresh"] = False
            self.assertEqual(StarChart._refresh_interval_ms(), 600000)
            config.pro_settings["auto_refresh"] = True
            self.assertEqual(StarChart._refresh_interval_ms(), 60000)
        finally:
            config.pro_settings["auto_refresh"] = old


class GLRenderSettingsTest(unittest.TestCase):
    def test_settings_has_gl_renderer_switch(self):
        get_app()
        from app.views.settings_view import SettingsView
        old_save = config.save
        old_gl = config.pro_settings.get("gl_renderer")
        config.save = lambda *a, **k: None
        try:
            view = SettingsView()
            self.assertTrue(hasattr(view, "gl_renderer_check"))
            view.gl_renderer_check.setChecked(not bool(old_gl))
            self.assertEqual(bool(config.pro_settings["gl_renderer"]), not bool(old_gl))
            view.deleteLater()
        finally:
            config.save = old_save
            config.pro_settings["gl_renderer"] = old_gl


class GLOverlayTest(unittest.TestCase):
    def setUp(self):
        get_app()
        try:
            from app.widgets.gl_hybrid_chart import GLHybridChart
        except Exception as e:  # pragma: no cover - 无 PyOpenGL 环境
            self.skipTest(f"OpenGL 不可用: {e}")
        self.chart = GLHybridChart()
        self.chart.resize(900, 700)
        self.chart._setup_view(900, 700)
        self.img = QImage(900, 700, QImage.Format.Format_ARGB32)
        self.painter = QPainter(self.img)
        self._old_mode = config.mode
        self._old_grid = config.pro_settings.get("show_ra_dec_grid")
        self._old_show_dso = config.pro_settings.get("show_dso")
        config.mode = "professional"
        config.pro_settings["show_ra_dec_grid"] = True
        config.pro_settings["show_dso"] = True

    def tearDown(self):
        self.painter.end()
        self.chart.deleteLater()
        config.mode = self._old_mode
        config.pro_settings["show_ra_dec_grid"] = self._old_grid
        config.pro_settings["show_dso"] = self._old_show_dso

    def test_grid_geometry_is_cached(self):
        from app.api.astronomy_api import sky
        lst = sky._approx_lst(datetime.now())
        first = self.chart._grid_paths(900, 700, lst)
        second = self.chart._grid_paths(900, 700, lst)
        self.assertIs(first, second)
        self.assertGreater(len(first), 3)

    def test_constellation_path_is_cached(self):
        self.chart._const_lines = {"测试座": [(0.0, 0.0, 30.0, 10.0)]}
        self.chart._ov_constellations(self.painter, 900, 700)
        path1 = self.chart._const_render_cache[1]
        self.chart._ov_constellations(self.painter, 900, 700)
        self.assertIs(self.chart._const_render_cache[1], path1)

    def test_camera_fov_is_draggable(self):
        self.chart.set_camera_fov({
            "fov_h_deg": 10.0, "fov_v_deg": 7.0, "show": True, "circular": False,
        })
        rect0 = self.chart._fov_rect(900, 700)
        self.assertIsNotNone(rect0)
        from PySide6.QtCore import QPointF
        self.chart._fov_center = QPointF(20, 10)
        rect1 = self.chart._fov_rect(900, 700)
        self.assertAlmostEqual(rect1.center().x() - rect0.center().x(), 20, delta=1.0)
        self.assertAlmostEqual(rect1.center().y() - rect0.center().y(), 10, delta=1.0)

    def test_aircraft_labels_do_not_raise_with_dense_traffic(self):
        self.chart._aircraft = [{
            "callsign": f"CS{i}", "altitude": 30.0, "azimuth": 180.0,
            "altitude_ft": 10000, "velocity_kmh": 800, "lat": 40, "lon": 116,
        } for i in range(30)]
        self.chart._hit_ac.clear()
        self.chart._ov_ac(self.painter, 900, 700)
        self.assertEqual(len(self.chart._hit_ac), 30)

    def test_camera_fov_can_be_hidden(self):
        self.chart.set_camera_fov({
            "fov_h_deg": 10.0, "fov_v_deg": 7.0, "show": False, "circular": False,
        })
        self.assertIsNone(self.chart._fov_rect(900, 700))

    def test_dso_hit_carries_ra_dec_and_name(self):
        from app.api.astronomy_api import sky
        lst = sky._approx_lst(datetime.now())
        self.chart._dsos = [{
            "id": "TEST1", "name": "TEST1", "cn": "测试天体", "type": "星系",
            "ra": lst * 15.0, "dec": 0.0, "mag": 2.0, "size": 10,
            "dist_ly": 100000, "bortle": 3, "desc": "测试",
        }]
        # GL 与 2D 现在共用场景里的 dso_visibility，不再自行重算 alt/az。
        self.chart._dso_visibility = [{
            "id": "TEST1", "altitude": 50.0, "azimuth": 180.0,
            "visible": True,
        }]
        self.chart._hit_dsos_list.clear()
        old_alt = config.pro_settings.get("dso_min_alt")
        config.pro_settings["dso_min_alt"] = 0
        try:
            self.chart._ov_dso(self.painter, 900, 700)
        finally:
            config.pro_settings["dso_min_alt"] = old_alt
        self.assertTrue(self.chart._hit_dsos_list)
        hit = self.chart._hit_dsos_list[0]
        self.assertIn("测试天体", hit["name"])
        self.assertAlmostEqual(hit["ra"], lst * 15.0, places=3)
        self.assertEqual(hit["dec"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class AstronomyConsistencyTest(unittest.TestCase):
    def test_moon_illumination_is_correct_way_round(self):
        from app.api.astronomy_api import moon_illumination
        self.assertAlmostEqual(moon_illumination(0.0), 0.0, places=6)
        self.assertAlmostEqual(moon_illumination(0.25), 0.5, places=6)
        self.assertAlmostEqual(moon_illumination(0.5), 1.0, places=6)
        self.assertAlmostEqual(moon_illumination(0.75), 0.5, places=6)

    def test_moon_path_is_empty_at_new_and_full_at_full(self):
        from PySide6.QtCore import QPointF
        from app.widgets.moon_phase import moon_bright_path
        self.assertTrue(moon_bright_path(QPointF(0, 0), 10, 0.0).isEmpty())
        self.assertFalse(moon_bright_path(QPointF(0, 0), 10, 0.5).isEmpty())

    def test_precession_moves_catalog_to_epoch_of_date(self):
        from datetime import datetime
        from app.api.astronomy_api import precess_j2000
        ra, dec = precess_j2000(101.287215, -16.716116,
                                datetime(2026, 10, 22, 12, 0))
        self.assertGreater(ra, 101.45)
        self.assertLess(ra, 101.75)
        self.assertAlmostEqual(dec, -16.7457, places=2)

    def test_site_timezone_offset_applies(self):
        from datetime import datetime, timezone
        from app.api.astronomy_api import to_local, to_utc
        old = getattr(config, "utc_offset_minutes", None)
        try:
            config.utc_offset_minutes = -300
            self.assertEqual(
                to_utc(datetime(2026, 1, 1, 12, 0)),
                datetime(2026, 1, 1, 17, 0, tzinfo=timezone.utc))
            local = to_local(datetime(2026, 1, 1, 17, 0, tzinfo=timezone.utc))
            self.assertEqual((local.hour, local.utcoffset().total_seconds()), (12, -18000))
        finally:
            config.utc_offset_minutes = old

    def test_dso_visibility_keeps_bright_above_horizon_objects(self):
        from datetime import datetime
        from app.api.astronomy_api import (sky, precess_j2000, radec_to_altaz,
                                           _load_dso)
        _load_dso()
        import app.api.astronomy_api as aa
        now = datetime.now()
        bright_above = []
        for obj in aa.DSO_CATALOG:
            mag = obj.get("mag")
            if not isinstance(mag, (int, float)) or mag > 8:
                continue
            ra, dec = precess_j2000(obj.get("ra", 0), obj.get("dec", 0), now)
            if radec_to_altaz(ra / 15.0, dec, config.latitude,
                              config.longitude, now).alt_deg > 0:
                bright_above.append(obj.get("id"))
        ids = {row.get("id") for row in sky.get_dso_visibility(now)}
        self.assertTrue(bright_above, "测试时地平面以上没有亮 DSO")
        self.assertTrue(set(bright_above).issubset(ids),
                        "可见性结果漏掉了地平线以上的亮 DSO")


class CacheAndDataHonestyTest(unittest.TestCase):
    def test_cached_forecast_never_calls_network_for_aqi(self):
        import time
        import unittest.mock as mock
        get_app()
        from app.views.forecast_view import ForecastView, _weather_key
        view = ForecastView()
        try:
            weather = {
                "weather": [{"main": "Clear", "description": "晴", "icon": "01d"}],
                "main": {"temp": 12.0, "feels_like": 10.0, "pressure": 1018, "humidity": 50},
                "visibility": 10000,
                "wind": {"speed": 2.0, "deg": 180},
                "clouds": {"all": 10},
            }
            view._weather_cache = weather
            view._weather_cache_key = _weather_key()
            view._weather_cache_time = time.time()
            view._env_cache = {"sun_alt": -30.0, "moon_alt": 40.0,
                               "moon_phase": {"phase": 0.5, "name": "满月"}}
            with mock.patch("app.views.forecast_view.get_air_pollution",
                            side_effect=AssertionError("不应在主线程联网")) as mocked:
                view._update_weather()
            mocked.assert_not_called()
        finally:
            view.deleteLater()

    def test_tonight_guide_ignores_synthetic_planets_and_fake_score(self):
        import unittest.mock as mock
        import app.api.astronomy_api as aa
        dt = datetime(2026, 10, 22, 22, 0)
        synthetic = {"name": "木星", "altitude": 40.0, "azimuth": 180.0,
                     "magnitude": -2.5, "synthetic": True}
        with (mock.patch.object(aa.sky, "get_moon_phase",
                                lambda *a, **k: {"phase": 0.5, "name": "满月",
                                                 "illumination": "100%"}),
              mock.patch.object(aa.sky, "get_moon_position",
                                lambda *a, **k: {"altitude": 40.0, "azimuth": 180.0}),
              mock.patch.object(aa.sky, "get_planet_positions",
                                lambda *a, **k: [synthetic]),
              mock.patch.object(aa.sky, "get_bright_stars_altaz",
                                lambda *a, **k: []),
              mock.patch("app.api.weather_api.get_weather",
                         lambda *a, **k: {"error": "no_key"})):
            guide = aa.get_tonight_guide(dt)
        self.assertFalse(any("木星" in t.get("name", "") for t in guide["targets"]))
        self.assertFalse(guide["score_known"])
        self.assertEqual(guide["rating"], 0)

    def test_tle_local_cache_has_timestamp(self):
        import tempfile
        from pathlib import Path
        from app.api.astronomy_api import SkyCalculator
        calc = SkyCalculator()
        old = calc._tle_file
        with tempfile.TemporaryDirectory() as d:
            calc._tle_file = Path(d) / "tle.json"
            calc._save_tle_local({25544: ("ISS", "1 a", "2 b")}, 123456.0)
            data, fetched_at = calc._load_tle_local()
        calc._tle_file = old
        self.assertEqual(fetched_at, 123456.0)
        self.assertEqual(data[25544], ("ISS", "1 a", "2 b"))


class BestWindowTest(unittest.TestCase):
    def test_best_window_uses_real_cross_midnight_events(self):
        from datetime import datetime, timezone
        from app.api.astronomy_api import sky
        if not sky._ensure_loaded():
            self.skipTest("本机没有可用星历")
        w = sky.get_best_window(datetime(2026, 10, 22, 14, 0,
                                        tzinfo=timezone.utc))
        self.assertNotEqual(w["start"], "--:--")
        self.assertNotEqual(w["end"], "--:--")
        self.assertGreater(w["duration_hours"], 0)
        self.assertIn("start_date", w)
        self.assertIn("end_date", w)
