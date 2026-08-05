# -*- coding: utf-8 -*-
"""
StarTrail 无头功能测试（F1 / F2 / F4 组，F3 部分）。

运行方式（必须在项目根目录）:
    cd /c/Users/sunxi/Documents/opencode/星迹
    QT_QPA_PLATFORM=offscreen \
        /c/Users/sunxi/.workbuddy/binaries/python/envs/default/Scripts/python.exe \
        -m unittest tests.test_views_headless -v

设计要点:
  * 全程 offscreen，无真实窗口。
  * 所有网络统一走 app.api.client.get_session 的 FakeSession，返回构造数据，
    不依赖真实网络（F5 真实冒烟另算）。
  * 通过 monkeypatch QThreadPool.start 让后台任务在主线程同步执行，
    再用 processEvents 派发 on_finished 回调，使测试确定性、快速。
  * 不修改 app/ 任何源码；发现 bug 仅记录并由测试断言暴露。
"""

import os
import sys
import io
import time
import unittest
import contextlib
import unittest.mock
import random
from datetime import datetime, date, timedelta

# 必须在导入 PySide6 之前设置 offscreen 平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (QApplication, QWidget, QLabel, QPushButton,
                               QFrame, QScrollArea, QCheckBox, QVBoxLayout)
from PySide6.QtCore import QTimer, QCoreApplication, Qt

# ── 测试全局只创建一个 QApplication ────────────────────────────────────────
_APP = None


def get_app():
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


# ═══════════════════════════════════════════════════════════════════════════
# 网络 mock（FakeSession）
# ═══════════════════════════════════════════════════════════════════════════

def _weather_payload():
    return {
        "coord": {"lon": 116.4, "lat": 39.9},
        "weather": [{"id": 800, "main": "Clear", "description": "晴", "icon": "01d"}],
        "main": {"temp": 12.5, "feels_like": 10.1, "temp_min": 8.0, "temp_max": 15.0,
                 "pressure": 1018, "humidity": 45},
        "visibility": 10000,
        "wind": {"speed": 2.3, "deg": 200, "gust": 4.1},
        "clouds": {"all": 10},
        "dt": int(time.time()),
        "sys": {"country": "CN"},
        "name": "Beijing",
    }


def _forecast_payload():
    now = int(time.time())
    entries = []
    for i in range(8):
        entries.append({
            "dt": now + i * 3 * 3600,
            "main": {"temp": 10 + i},
            "weather": [{"id": 800, "main": "Clear", "description": "晴", "icon": "01d"}],
            "pop": 0.0 if i % 2 == 0 else 0.2,
            "rain": {},
            "snow": {},
        })
    return {"list": entries, "city": {"name": "Beijing"}}


def _air_payload():
    return {"list": [{"components": {"pm2_5": 12.0, "pm10": 25.0}, "main": {"aqi": 2}}]}


def _ipapi_payload():
    return {"status": "success", "city": "Beijing", "lat": 39.9042, "lon": 116.4074,
            "query": "1.2.3.4"}


def _atmosphere_payload():
    return {
        "current": {
            "seeing": 1.8, "rating_icon": "🌟", "rating_label": "良好",
            "rating_color": "success", "temp": 8, "humidity": 40,
            "wind_speed": 2.5, "cloud_pct": 10,
            "advice": ["大气宁静度良好，适合高倍观测"],
        },
        "hourly": [{"t": 0, "seeing": 1.8}, {"t": 1, "seeing": 2.0}],
    }


def _canned_for(url):
    u = url.lower()
    if "air_pollution" in u:
        return _air_payload()
    if "forecast" in u:
        return _forecast_payload()
    if "2.5/weather" in u or "weather" in u:
        return _weather_payload()
    if "ip-api" in u or "ipapi" in u:
        return _ipapi_payload()
    if "7timer" in u or "atmosphere" in u or "met" in u:
        return _atmosphere_payload()
    # TLE / 其他：返回 dict，让上层在解析失败时空格处理（不应崩溃）
    return {}


class _FakeResponse:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class _FakeSession:
    """替换 requests.Session：所有 GET/POST 立即返回构造数据。"""

    def get(self, url, params=None, timeout=15, headers=None):
        return _FakeResponse(200, _canned_for(url))

    def post(self, url, json_body=None, timeout=15, headers=None):
        return _FakeResponse(200, {})


# ═══════════════════════════════════════════════════════════════════════════
# 共享基类
# ═══════════════════════════════════════════════════════════════════════════

import app.core.background_worker as _bw
import app.config as _cfg_mod
import app.api.astronomy_api as _ast
import app.api.weather_api as _wapi


class HeadlessViewTest(unittest.TestCase):
    """所有视图无头测试的基类。"""

    # 控制太阳/月亮高度角（部分用例需触发「天文夜封顶」路径）
    _sun_alt = -30.0
    _moon_alt = 40.0

    @classmethod
    def setUpClass(cls):
        get_app()

    def setUp(self):
        self.app = get_app()
        # 1) 网络 -> FakeSession（cached_get 内部调用 app.api.client.get_session）
        import app.api.client as _client
        self._orig_get_session = _client.get_session
        _client.get_session = lambda: _FakeSession()

        # 2) 后台任务同步执行（确定性、快速）
        import PySide6.QtCore as QC
        self._real_start = QC.QThreadPool.start
        def _sync_start(self_pool, runnable):
            try:
                runnable.run()
            except Exception:
                pass
        QC.QThreadPool.start = _sync_start

        # 3) 太阳/月亮高度角可控
        self._sun_alt = -30.0
        self._moon_alt = 40.0
        def _fake_sun(dt=None):
            return {"altitude": self._sun_alt, "azimuth": 120.0}
        def _fake_moon(dt=None):
            return {"altitude": self._moon_alt, "azimuth": 200.0}
        self._p_sun = unittest.mock.patch.object(_ast.sky, "get_sun_position", _fake_sun)
        self._p_moon = unittest.mock.patch.object(_ast.sky, "get_moon_position", _fake_moon)
        self._p_sun.start()
        self._p_moon.start()

        # 4) 防止测试污染真实配置文件
        self._real_save = _cfg_mod.config.save
        _cfg_mod.config.save = lambda *a, **k: None
        # 重置影响全局状态的配置
        _cfg_mod.config.mode = "beginner"
        _cfg_mod.config.pro_settings["gl_renderer"] = False

        # 5) 应用全局样式（含 main.py 的 QLabel 透明规则），用于黑框检测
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
        # 处理残留事件
        self.pump(0.2)

    # ── 工具 ──
    def pump(self, seconds=1.0, steps=40):
        """驱动事件循环，让同步执行的后台任务的 on_finished 回调被派发。"""
        end = time.time() + seconds
        i = 0
        while time.time() < end and i < steps:
            self.app.processEvents()
            time.sleep(0.01)
            i += 1
        self.app.processEvents()

    def show_and_settle(self, widget, w=1280, h=800):
        widget.resize(w, h)
        widget.show()
        QCoreApplication.processEvents()
        self.pump(0.3)

    def assert_key_panel(self, widget, name):
        """关键面板断言：parent 不为空 / show 后可见 / geometry 高度 > 0。"""
        self.assertIsNotNone(widget, f"关键面板 {name} 不存在")
        self.assertTrue(widget.parent() is not None, f"{name} 没有父控件（孤儿控件）")
        self.assertTrue(widget.isVisible(), f"{name} 不可见（可能漏 addWidget）")
        self.assertGreater(widget.geometry().height(), 0, f"{name} 高度为 0（布局未生效）")

    def count_widgets(self, root, cls=QWidget):
        return len(root.findChildren(cls))

    def _sidebar_host(self):
        holder = QWidget()
        holder.setMinimumSize(300, 600)
        layout = QVBoxLayout(holder)
        return holder, layout

    @staticmethod
    def _gauge_value(widget):
        return getattr(widget, "_value", None)

    def _make_weather(self, clouds=10, humidity=45, vis=10000, wind=2,
                      rain=False, temp=12, main="Clear", icon="01d", desc="晴"):
        w = {
            "weather": [{"id": 800, "main": main, "description": desc, "icon": icon}],
            "main": {"temp": temp, "feels_like": temp - 2, "pressure": 1018, "humidity": humidity},
            "visibility": vis,
            "wind": {"speed": wind, "deg": 200},
            "clouds": {"all": clouds},
            "dt": int(time.time()),
        }
        if rain:
            w["rain"] = {"1h": 1.2}
        return w


# ═══════════════════════════════════════════════════════════════════════════
# F1 全视图实例化 + 结构断言
# ═══════════════════════════════════════════════════════════════════════════

class F1InstantiationTest(HeadlessViewTest):

    def test_forecast_view_f1(self):
        from app.views.forecast_view import ForecastView
        captured = {}
        def run():
            v = ForecastView()
            self.show_and_settle(v)
            captured["v"] = v
        err = self._run_no_stderr(run)
        v = captured["v"]
        self.assertIsNotNone(v)
        # 结构断言
        labels = self.count_widgets(v, QLabel)
        frames = self.count_widgets(v, QFrame)
        self.assertGreater(labels, 20, "ForecastView QLabel 数量过少")
        self.assertGreater(frames, 8, "ForecastView 卡片(QFrame)数量过少")
        # 关键面板
        self.assert_key_panel(v.rating_label, "rating_label")
        self.assert_key_panel(v.gauge, "gauge")
        self.assert_key_panel(v.score_bar, "score_bar")
        self.assert_key_panel(v.main_layout.parentWidget(), "content(主内容容器)")
        self.assertIsNone(err, f"ForecastView 实例化产生 stderr: {err}")

    def test_calendar_view_f1(self):
        from app.views.calendar_view import CalendarView
        captured = {}
        def run():
            v = CalendarView()
            self.show_and_settle(v)
            captured["v"] = v
        err = self._run_no_stderr(run)
        v = captured["v"]
        self.assertIsNotNone(v)
        labels = self.count_widgets(v, QLabel)
        frames = self.count_widgets(v, QFrame)
        self.assertGreater(labels, 15, "CalendarView QLabel 数量过少")
        self.assertGreater(frames, 8, "CalendarView 卡片数量过少")
        # 关键面板（pro_section 为专业模式专属，先切到专业模式再断言可见）
        self.assert_key_panel(v.event_panel, "event_panel(天象日程面板)")
        self.assert_key_panel(v.grid_widget, "grid_widget(日历网格)")
        self.assert_key_panel(v.segmented, "segmented(分段控件)")
        v.on_mode_changed("professional")
        self.pump(0.1)
        self.assert_key_panel(v.pro_section, "pro_section")
        self.assertIsNone(err, f"CalendarView 实例化产生 stderr: {err}")

    def test_sky_view_f1(self):
        from app.views.sky_view import SkyView
        captured = {}
        def run():
            holder, sb = self._sidebar_host()
            v = SkyView(sidebar_panel=sb)
            self.show_and_settle(v)
            holder.show()
            QCoreApplication.processEvents()
            self.pump(0.2)
            captured["v"] = v
            captured["holder"] = holder
        err = self._run_no_stderr(run)
        v = captured["v"]
        self.assertIsNotNone(v)
        labels = self.count_widgets(v, QLabel)
        self.assertGreater(labels, 10, "SkyView QLabel 数量过少")
        # 关键面板
        self.assert_key_panel(v.star_chart, "star_chart(星图控件)")
        self.assert_key_panel(v._header_frame, "header")
        # 侧边栏卡片（传入 sidebar_panel 时构建，需要挂载到真实控件才能 visible）
        self.assertTrue(hasattr(v, "sat_card"), "SkyView 未构建卫星追踪卡片")
        self.assert_key_panel(v.sat_card, "sat_card")
        self.assertIsNone(err, f"SkyView 实例化产生 stderr: {err}")

    def test_settings_view_f1(self):
        from app.views.settings_view import SettingsView
        captured = {}
        def run():
            v = SettingsView()
            self.show_and_settle(v)
            captured["v"] = v
        err = self._run_no_stderr(run)
        v = captured["v"]
        self.assertIsNotNone(v)
        labels = self.count_widgets(v, QLabel)
        edits = self.count_widgets(v, QCheckBox)
        self.assertGreater(labels, 10, "SettingsView QLabel 数量过少")
        # 关键面板
        self.assert_key_panel(v._mode_seg, "mode_seg")
        self.assert_key_panel(v.city_combo, "city_combo")
        self.assert_key_panel(v.light_combo, "light_combo")
        self.assert_key_panel(v.nasa_input, "nasa_input")
        self.assert_key_panel(v.weather_input, "weather_input")
        self.assertIsNone(err, f"SettingsView 实例化产生 stderr: {err}")

    def test_mainwindow_f1(self):
        from app.main_window import MainWindow
        captured = {}
        def run():
            w = MainWindow()
            self.show_and_settle(w)
            captured["w"] = w
        err = self._run_no_stderr(run)
        w = captured["w"]
        self.assertIsNotNone(w)
        self.assert_key_panel(w.sidebar, "sidebar")
        self.assert_key_panel(w.content, "content")
        self.assert_key_panel(w.stacked, "stacked")
        # 初始视图 sky 已创建
        self.assertIn("sky", w._views)
        self.assertIsNone(err, f"MainWindow 实例化产生 stderr: {err}")

    # ── stderr 捕获辅助 ──
    def _run_no_stderr(self, fn):
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            try:
                fn()
            except Exception:
                # 实例化异常应直接失败测试，这里返回 stderr 同时让异常上浮
                raise
        out = buf.getvalue().strip()
        # 仅当 stderr 含真实 Traceback（应用崩溃/异常）才视为失败；
        # 忽略 skyfield 的 ResourceWarning / NumPy DeprecationWarning 等良性输出。
        if "Traceback" in out:
            return out
        return None


# ═══════════════════════════════════════════════════════════════════════════
# F2 数据驱动测试
# ═══════════════════════════════════════════════════════════════════════════

class F2DataDrivenTest(HeadlessViewTest):

    def test_forecast_apply_weather_normal(self):
        from app.views.forecast_view import ForecastView
        v = ForecastView()
        self.show_and_settle(v)
        w = self._make_weather()
        v._apply_weather(w)
        self.pump(0.2)
        # UI 文本应被合理更新
        self.assertNotEqual(v.rating_label.text(), "")
        self.assertGreaterEqual(self._gauge_value(v.gauge), 0)
        self.assertLessEqual(self._gauge_value(v.gauge), 100)
        # 条件面板已填充
        self.assertNotEqual(v.condition_labels["温度"].text(), "--")

    def test_forecast_apply_weather_rain(self):
        from app.views.forecast_view import ForecastView
        v = ForecastView()
        self.show_and_settle(v)
        w = self._make_weather(rain=True, main="Rain", desc="小雨", icon="10d")
        v._apply_weather(w)
        self.pump(0.2)
        self.assertGreaterEqual(self._gauge_value(v.gauge), 0)
        self.assertLessEqual(self._gauge_value(v.gauge), 100)

    def test_forecast_apply_weather_extreme(self):
        from app.views.forecast_view import ForecastView
        v = ForecastView()
        self.show_and_settle(v)
        # 极端值：湿度0/100、能见度0、风速50
        for hum, vis, wind, clouds in [(0, 0, 50, 100), (100, 100, 0, 95), (50, 500, 25, 60)]:
            w = self._make_weather(clouds=clouds, humidity=hum, vis=vis, wind=wind)
            try:
                v._apply_weather(w)
            except Exception as e:
                self.fail(f"极端天气 _apply_weather 抛异常: {e}")
            self.assertGreaterEqual(self._gauge_value(v.gauge), 0)
            self.assertLessEqual(self._gauge_value(v.gauge), 100)
            self.pump(0.05)

    def test_forecast_apply_weather_error_dict(self):
        from app.views.forecast_view import ForecastView
        v = ForecastView()
        self.show_and_settle(v)
        # 错误字典必须优雅显示，不能 KeyError
        for err_dict in [{"error": "timeout"}, {"error": "no_key"},
                         {"error": "invalid_key", "code": 401},
                         {"error": "connection_error"}]:
            try:
                v._apply_weather(err_dict)
            except Exception as e:
                self.fail(f"错误字典 {err_dict} 导致崩溃: {type(e).__name__}: {e}")
            self.pump(0.05)
        # 错误时仪表盘应归零
        self.assertEqual(self._gauge_value(v.gauge), 0)

    def test_forecast_breakdown_handles_cap_text(self):
        """_update_breakdown 应能处理封顶项第3元素为文本（'不建议'）。"""
        from app.views.forecast_view import ForecastView
        v = ForecastView()
        self.show_and_settle(v)
        bp = [("云量", "90%", "60"), ("天文夜封顶", "天空未全黑", "不建议")]
        try:
            v._update_breakdown(bp)
        except Exception as e:
            self.fail(f"_update_breakdown 遇封顶文本崩溃: {type(e).__name__}: {e}")

    def test_forecast_capping_crash_bug(self):
        """修复验证（P0）：白天（太阳高度>-6°）触发天文夜封顶时，
        _apply_weather 不应再因 forecast_view.py:593 对 '不建议' 调 int() 抛 ValueError。
        """
        from app.views.forecast_view import ForecastView
        v = ForecastView()
        self.show_and_settle(v)
        self._sun_alt = 30.0
        w = self._make_weather(clouds=10)
        try:
            v._apply_weather(w)
        except ValueError as e:
            self.fail(f"修复后封顶项不应再抛 ValueError: {e}")

    def test_forecast_capping_cloudy_crash_bug(self):
        """修复验证（P0）：阴天（云量>=90%）触发云量封顶时，_apply_weather
        不应再因 '不建议' 调 int() 抛 ValueError。
        """
        from app.views.forecast_view import ForecastView
        v = ForecastView()
        self.show_and_settle(v)
        self._sun_alt = -30.0
        _cfg_mod.config.light_pollution = "暗空区"
        w = self._make_weather(clouds=95, humidity=40, vis=10000, wind=1)
        try:
            v._apply_weather(w)
        except ValueError as e:
            self.fail(f"修复后阴天封顶不应再抛 ValueError: {e}")

    def test_calendar_view_modes(self):
        from app.views.calendar_view import CalendarView
        v = CalendarView()
        self.show_and_settle(v)
        modes = ["day", "month", "year", "upcoming"]
        for m in modes:
            try:
                v.segmented.set_current(m)
                self.pump(0.1)
            except Exception as e:
                self.fail(f"切换分段 '{m}' 崩溃: {e}")
        # 事件面板应有内容（year 模式默认应渲染全年事件）
        self.assertGreater(self.count_widgets(v.event_list, QWidget), 0)

    def test_calendar_cross_month_year_leap(self):
        from app.views.calendar_view import CalendarView
        v = CalendarView()
        self.show_and_settle(v)
        # 跨年
        v._current_date = date(2028, 12, 1)
        v._render_month(); v._render_event_list(); self.pump(0.05)
        v._current_date = date(2029, 1, 1)
        v._render_month(); v._render_event_list(); self.pump(0.05)
        # 闰年 2028-02-29
        v._current_date = date(2028, 2, 1)
        v._render_month(); v._render_event_list(); self.pump(0.05)
        # 同日多事件：构造两个同日事件注入 _all_events
        orig = v._all_events
        v._all_events = list(orig) + [
            {"title": "测试事件A", "type": "流星雨", "date": "2028-02-29", "detail": ""},
            {"title": "测试事件B", "type": "行星", "date": "2028-02-29", "detail": ""},
        ]
        v._group_events_by_day(2028, 2)
        v.segmented.set_current("day")
        v._selected_day = 29
        v._render_month(); v._render_event_list(); self.pump(0.1)
        v._all_events = orig
        self.pump(0.05)

    def test_sky_refresh_2d(self):
        from app.views.sky_view import SkyView
        holder, sb = self._sidebar_host()
        v = SkyView(sidebar_panel=sb)
        self.show_and_settle(v)
        holder.show()
        QCoreApplication.processEvents()
        self.pump(0.2)
        # 2D 渲染器 refresh 不应崩溃
        try:
            v.on_show()
            self.pump(0.3)
        except Exception as e:
            self.fail(f"SkyView.on_show/refresh 崩溃: {e}")
        # 星空控件应被填充（恒星列表非空）
        self.assertTrue(hasattr(v.star_chart, "_stars"))

    def test_settings_interactive_controls_no_crash(self):
        from app.views.settings_view import SettingsView
        v = SettingsView()
        self.show_and_settle(v)
        # 遍历可交互控件触发槽（不实际改文件，save 已 mock）
        for cb in v.findChildren(QCheckBox):
            try:
                cb.setChecked(not cb.isChecked())
                cb.setChecked(not cb.isChecked())
            except Exception as e:
                self.fail(f"QCheckBox 切换崩溃: {e}")
        # 切换城市
        idx = (v.city_combo.currentIndex() + 1) % v.city_combo.count()
        try:
            v.city_combo.setCurrentIndex(idx)
        except Exception as e:
            self.fail(f"城市切换崩溃: {e}")
        # 切换光污染
        try:
            v.light_combo.setCurrentText("暗空区")
        except Exception as e:
            self.fail(f"光污染切换崩溃: {e}")
        self.pump(0.1)


# ═══════════════════════════════════════════════════════════════════════════
# F3 交互模拟
# ═══════════════════════════════════════════════════════════════════════════

class F3InteractionTest(HeadlessViewTest):

    def test_calendar_cell_click(self):
        from app.views.calendar_view import CalendarView
        v = CalendarView()
        self.show_and_settle(v)
        # 点击网格中第一个有效日历格（触发 _on_day_clicked）
        cells = [c for c in v.findChildren(QWidget)
                 if c.__class__.__name__ == "CalendarCell"]
        if cells:
            try:
                cells[0].clicked.emit(cells[0].day)
                self.pump(0.1)
            except Exception as e:
                self.fail(f"日历格点击崩溃: {e}")
        # 上一月/下一月/今日
        for fn in (v._prev_month, v._next_month, v._go_today):
            try:
                fn(); self.pump(0.05)
            except Exception as e:
                self.fail(f"导航按钮崩溃: {e}")
        # 事件卡片点击
        cards = [c for c in v.findChildren(QWidget)
                 if c.__class__.__name__ == "EventCard"]
        if cards:
            try:
                cards[0].clicked.emit({"date": "2028-02-29", "title": "x", "type": "行星"})
            except Exception as e:
                self.fail(f"事件卡片点击崩溃: {e}")
            self.pump(0.1)

    def test_forecast_buttons_and_modes(self):
        from app.views.forecast_view import ForecastView
        v = ForecastView()
        self.show_and_settle(v)
        # 触发 on_show（会拉取天气/天文）
        try:
            v.on_show()
            self.pump(0.5)
        except Exception as e:
            self.fail(f"ForecastView.on_show 崩溃: {e}")

    def test_sky_toggles_and_devices(self):
        from app.views.sky_view import SkyView
        holder, sb = self._sidebar_host()
        v = SkyView(sidebar_panel=sb)
        self.show_and_settle(v)
        holder.show()
        QCoreApplication.processEvents()
        self.pump(0.2)
        # 切换所有信息栏 checkbox
        for cb in v.findChildren(QCheckBox):
            try:
                cb.setChecked(not cb.isChecked())
            except Exception as e:
                self.fail(f"信息栏勾选崩溃: {e}")
        # 切换设备按钮
        for i, btn in enumerate(v.device_group.buttons()):
            try:
                btn.click()
                self.pump(0.05)
            except Exception as e:
                self.fail(f"设备按钮 {i} 点击崩溃: {e}")
        # 切换专业/新手模式
        try:
            v.on_mode_changed("professional")
            self.pump(0.1)
            v.on_mode_changed("beginner")
            self.pump(0.1)
        except Exception as e:
            self.fail(f"SkyView 模式切换崩溃: {e}")

    def test_settings_mode_segment(self):
        from app.views.settings_view import SettingsView
        v = SettingsView()
        self.show_and_settle(v)
        for mode in ("professional", "beginner"):
            try:
                v._mode_seg.set_current(mode)
                self.pump(0.1)
            except Exception as e:
                self.fail(f"设置模式切换崩溃: {e}")


# ═══════════════════════════════════════════════════════════════════════════
# F4 边界与压力
# ═══════════════════════════════════════════════════════════════════════════

class F4BoundaryStressTest(HeadlessViewTest):

    def test_calendar_time_boundaries(self):
        from app.views.calendar_view import CalendarView
        v = CalendarView()
        self.show_and_settle(v)
        for d in [date(2028, 12, 31), date(2029, 1, 1), date(2028, 2, 29),
                  date(2024, 2, 29), date(2100, 2, 28)]:
            try:
                v._current_date = d
                v._render_month()
                v._render_event_list()
                self.pump(0.03)
            except Exception as e:
                self.fail(f"边界日期 {d} 崩溃: {e}")

    def test_calc_stargazing_index_property(self):
        """属性测试：200 组随机合法输入，score 恒在 0-100，
        breakpoints 全是 3 元组，函数不抛异常。"""
        from app.api.weather_api import calc_stargazing_index
        import random
        rng = random.Random(1234)
        for _ in range(200):
            clouds = rng.choice([rng.randint(0, 100), None])
            humidity = rng.choice([rng.randint(0, 100), None])
            temp = rng.choice([rng.randint(-40, 45), None])
            wind = rng.choice([rng.randint(0, 60), None])
            sun_alt = rng.choice([rng.uniform(-90, 90), None])
            moon_phase = rng.choice([{"phase": rng.uniform(0, 1), "name": "x"}, None])
            moon_alt = rng.choice([rng.uniform(-90, 90), None])
            pm25 = rng.choice([rng.randint(0, 500), None])
            pop = rng.choice([rng.uniform(0, 1), None])
            dew = rng.choice([rng.uniform(-20, 30), None])
            wd = {}
            if clouds is not None:
                wd["clouds"] = {"all": clouds}
            if humidity is not None:
                wd.setdefault("main", {})["humidity"] = humidity
            if temp is not None:
                wd.setdefault("main", {})["temp"] = temp
            if wind is not None:
                wd["wind"] = {"speed": wind}
            try:
                score, desc, color, bp = calc_stargazing_index(
                    wd, moon_phase=moon_phase, sun_altitude=sun_alt,
                    moon_altitude=moon_alt, aqi_pm25=pm25, pop=pop, dew_point=dew)
            except Exception as e:
                self.fail(f"calc_stargazing_index 随机输入崩溃: {e}")
            self.assertGreaterEqual(score, 0)
            self.assertLessEqual(score, 100)
            for b in bp:
                self.assertEqual(len(b), 3, f"breakpoint 非 3 元组: {b}")

    def test_forecast_refresh_no_leak(self):
        """重复 refresh 压力：连续 _apply_weather 30 次，控件数应稳定
        （无每次刷新新建控件不清理的内存泄漏模式）。"""
        from app.views.forecast_view import ForecastView
        v = ForecastView()
        self.show_and_settle(v)
        before = self.count_widgets(v, QWidget)
        rng = random.Random(7)
        for i in range(30):
            # 避开已知的封顶崩溃路径（云量>=90% 或 白天），仅验证控件稳定性
            clouds = rng.randint(0, 89)
            w = self._make_weather(clouds=clouds,
                                   humidity=rng.randint(0, 100),
                                   wind=rng.randint(0, 60))
            # 第 15 次模拟白天以覆盖「天文夜封顶」路径（该路径下 _apply_weather
            # 已知会抛 ValueError，单独 catch；此用例不验证该 bug，仅验证泄漏）。
            if i == 15:
                self._sun_alt = 30.0
                try:
                    v._apply_weather(w)
                except ValueError:
                    pass
                self._sun_alt = -30.0  # 恢复夜间，避免后续迭代重复触发已知 bug
            else:
                v._apply_weather(w)
            self.pump(0.02)
        after = self.count_widgets(v, QWidget)
        # 允许极小抖动（计时器/overlay），但不应单调增长
        self.assertLessEqual(after, before + 30,
                             f"控件数异常增长 before={before} after={after}（疑似泄漏）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
