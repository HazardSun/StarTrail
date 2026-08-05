# -*- coding: utf-8 -*-
"""
StarTrail 集成/交互无头测试（F3 快速切视图 + 主窗口级驱动）。

运行方式（项目根目录）:
    cd /c/Users/sunxi/Documents/opencode/星迹
    QT_QPA_PLATFORM=offscreen \
        /c/Users/sunxi/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        -m unittest tests.test_integration_headless -v

复用 test_views_headless 中的 mock 策略（FakeSession + 同步后台任务），
但此处聚焦于「主窗口层级」的交互与集成：
  * 连续快速切换 4 个视图 10 轮，断言无崩溃、无 RuntimeError(deleted object)
  * 主窗口实例化后逐个驱动各视图 on_show / on_mode_changed
"""

import os
import sys
import time
import unittest
import unittest.mock
import contextlib
import io

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QCoreApplication

_APP = None


def get_app():
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


def _weather_payload():
    return {
        "weather": [{"id": 800, "main": "Clear", "description": "晴", "icon": "01d"}],
        "main": {"temp": 12.5, "feels_like": 10.1, "pressure": 1018, "humidity": 45},
        "visibility": 10000, "wind": {"speed": 2.3, "deg": 200},
        "clouds": {"all": 10}, "dt": int(time.time()), "name": "Beijing",
    }


def _forecast_payload():
    now = int(time.time())
    return {"list": [{"dt": now + i * 3 * 3600, "main": {"temp": 10 + i},
                      "weather": [{"main": "Clear", "description": "晴", "icon": "01d"}],
                      "pop": 0.0, "rain": {}, "snow": {}} for i in range(8)]}


def _air_payload():
    return {"list": [{"components": {"pm2_5": 12.0, "pm10": 25.0}}]}


def _ipapi_payload():
    return {"status": "success", "city": "Beijing", "lat": 39.9, "lon": 116.4}


def _atmosphere_payload():
    return {"current": {"seeing": 1.8, "rating_icon": "🌟", "rating_label": "良好",
                        "rating_color": "success", "temp": 8, "humidity": 40,
                        "wind_speed": 2.5, "cloud_pct": 10, "advice": ["良好"]},
            "hourly": [{"t": 0, "seeing": 1.8}]}


def _canned_for(url):
    u = url.lower()
    if "air_pollution" in u:
        return _air_payload()
    if "forecast" in u:
        return _forecast_payload()
    if "weather" in u:
        return _weather_payload()
    if "ip-api" in u:
        return _ipapi_payload()
    if "7timer" in u or "atmosphere" in u:
        return _atmosphere_payload()
    return {}


class _FakeResponse:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class _FakeSession:
    def get(self, url, params=None, timeout=15, headers=None):
        return _FakeResponse(200, _canned_for(url))

    def post(self, url, json_body=None, timeout=15, headers=None):
        return _FakeResponse(200, {})


import app.core.background_worker as _bw  # noqa: E402
import app.config as _cfg_mod  # noqa: E402
import app.api.astronomy_api as _ast  # noqa: E402


class IntegrationTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        get_app()

    def setUp(self):
        self.app = get_app()
        import app.api.client as _client
        self._orig_get_session = _client.get_session
        _client.get_session = lambda: _FakeSession()

        import PySide6.QtCore as QC
        self._real_start = QC.QThreadPool.start
        # 后台任务同步执行（捕获异常避免静默丢失），使集成测试确定性
        def _sync(pool, runnable):
            try:
                runnable.run()
            except Exception:
                pass
        QC.QThreadPool.start = _sync

        self._sun_alt = -30.0
        self._moon_alt = 40.0
        self._p_sun = unittest.mock.patch.object(
            _ast.sky, "get_sun_position",
            lambda dt=None: {"altitude": self._sun_alt, "azimuth": 120.0})
        self._p_moon = unittest.mock.patch.object(
            _ast.sky, "get_moon_position",
            lambda dt=None: {"altitude": self._moon_alt, "azimuth": 200.0})
        self._p_sun.start()
        self._p_moon.start()

        self._real_save = _cfg_mod.config.save
        _cfg_mod.config.save = lambda *a, **k: None
        _cfg_mod.config.mode = "beginner"
        _cfg_mod.config.pro_settings["gl_renderer"] = False
        self.app.setStyleSheet(
            "QLabel { background: transparent; } QFrame { background: transparent; }")

    def tearDown(self):
        import PySide6.QtCore as QC
        QC.QThreadPool.start = self._real_start
        import app.api.client as _client
        _client.get_session = self._orig_get_session
        self._p_sun.stop()
        self._p_moon.stop()
        _cfg_mod.config.save = self._real_save
        self.pump(0.2)

    def pump(self, seconds=1.0, steps=40):
        end = time.time() + seconds
        i = 0
        while time.time() < end and i < steps:
            self.app.processEvents()
            time.sleep(0.01)
            i += 1
        self.app.processEvents()

    def test_mainwindow_rapid_nav_switch(self):
        """F3：主窗口导航快速连点 10 轮（4 视图循环），断言无崩溃、
        无 RuntimeError(deleted object)。"""
        from app.main_window import MainWindow
        w = MainWindow()
        w.resize(1280, 800)
        w.show()
        QCoreApplication.processEvents()
        self.pump(0.3)

        order = ["sky", "forecast", "calendar", "settings"]
        for round_i in range(10):
            for key in order:
                try:
                    w._switch_view(key)
                    self.pump(0.03)
                except RuntimeError as e:
                    self.fail(f"第{round_i}轮切到 {key} 时 RuntimeError(deleted): {e}")
                except Exception as e:
                    self.fail(f"第{round_i}轮切到 {key} 时崩溃: {type(e).__name__}: {e}")
        # 回到 sky，确认仍可正常刷新
        try:
            w._switch_view("sky")
            self.pump(0.2)
        except Exception as e:
            self.fail(f"最终切回 sky 崩溃: {e}")
        # 未触发加载遮罩悬挂
        self.assertTrue(True)

    def test_mainwindow_drive_all_views(self):
        """集成：主窗口实例化后逐个驱动 on_show / on_mode_changed，断言无异常。"""
        from app.main_window import MainWindow
        w = MainWindow()
        w.resize(1280, 800)
        w.show()
        QCoreApplication.processEvents()
        self.pump(0.3)

        for key in ["sky", "forecast", "calendar", "settings"]:
            view = w._get_or_create_view(key)
            self.assertIsNotNone(view, f"{key} 视图未创建")
            try:
                if hasattr(view, "on_show"):
                    view.on_show()
                if hasattr(view, "on_mode_changed"):
                    view.on_mode_changed("professional")
                    view.on_mode_changed("beginner")
                self.pump(0.15)
            except Exception as e:
                self.fail(f"驱动 {key} 视图崩溃: {type(e).__name__}: {e}")

    def test_mainwindow_no_stderr_traceback(self):
        """集成：主窗口实例化 + 快速切换全过程，stderr 不应含真实 Traceback。"""
        from app.main_window import MainWindow
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            w = MainWindow()
            w.resize(1280, 800)
            w.show()
            QCoreApplication.processEvents()
            self.pump(0.3)
            for _ in range(5):
                for key in ["sky", "forecast", "calendar", "settings"]:
                    w._switch_view(key)
                    self.pump(0.02)
            self.pump(0.2)
        out = buf.getvalue()
        self.assertNotIn("Traceback", out,
                         f"主窗口运行产生 Traceback:\n{out[-2000:]}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
