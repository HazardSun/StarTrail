import traceback
from datetime import datetime
from time import monotonic

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QBoxLayout, QLabel,
                               QFrame, QPushButton, QButtonGroup, QSizePolicy,
                               QCheckBox, QSpinBox, QComboBox)
from PySide6.QtCore import Qt, QTimer, QPointF, Signal
from PySide6.QtGui import QGuiApplication
from shiboken6 import isValid
from app.core.shutdown import safe_single_shot

from app.theme import Theme
from app.config import config
from app.widgets.sky_projection import PROJECTIONS, PROJECTION_KEYS
from app.widgets.sky_scene import SkyScene
from app.widgets.star_chart import ProjectedSkyChart, StarChart
from app.widgets.glass_card import GlassCard
from app.widgets.camera_sim import CameraPanel
from app.api.adsb_api import fetch_aircraft, get_aircraft_status
from app.widgets.collapsible_card import CollapsibleCard
from app.widgets.guide_card import GuidePanel
from app.api.astronomy_api import sky, DEVICE_CONFIGS, get_tonight_guide
from app.core.time_utils import site_now
from app.widgets.seeing_chart import SeeingChart
from app.widgets.ui_kit import StatusPill


def _dso_display_name(t: dict) -> str:
    """DSO 列表显示名：优先去掉 name 里冗余的 "(NGCxxxx)" 括号部分。"""
    raw = str(t.get("name", "") or "")
    # "M011 (NGC6705)" → "M011"；"NGC6705" → "NGC6705"
    if "(" in raw:
        return raw.split("(")[0].strip()
    return raw


class DeviceButton(QPushButton):
    def __init__(self, config, parent=None):
        super().__init__(parent)
        self._dev_config = config
        self.setCheckable(True)
        self.setText(f"{config['icon']}  {config['name']}")
        self.setToolTip(f"星等上限: {config['mag_limit']} · {config['desc']}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(32)
        sizePolicy = QSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.setSizePolicy(sizePolicy)


class SkyView(QWidget):
    scene_ready = Signal()

    def __init__(self, sidebar_panel=None):
        super().__init__()
        self.setObjectName("view")
        self._sidebar_panel = sidebar_panel
        self._current_mode = config.mode
        # E14：2D/GL 共用同一份场景快照，切渲染器时不再各算一遍。
        self._scene = SkyScene()
        self._gl_failed = False
        self._ac_request = 0
        self._atmos_request = 0
        self._atmos_loaded = None
        self._dso_request = 0
        self._last_ac_update = 0
        self._cached_ac = "✈ 加载中..."
        self._last_sat_update = 0
        self._cached_sat_lines = "🛰 加载中..."
        self._cached_iss_pass = ""
        self._sat_loading_since = datetime.now().timestamp()
        self._sidebar_site = self._site_key()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._build_guide_panel()
        self._build_header(layout)
        self._build_camera_panel(layout)
        self._build_chart(layout)
        self._build_info_bar(layout)

        # 首屏关键路径：星表冷加载约 250ms，GL 上下文创建要 1s 以上。
        # 在窗口 show() 之前就提交场景计算，让后台线程与 OpenGL 初始化并行；
        # 否则要等 show() + 事件循环启动后才开始算，窗口出现后还会空等一整轮。
        self.star_chart.refresh()

        self._update_timer = self._start_timer()

    def _build_guide_panel(self):
        self._guide_panel = None
        self._guide_card = None
        self._guide_loading = False
        self._guide_ready_to_load = False
        self._guide_key = None
        self._guide_retry = 0
        # 首屏优先让星表/星历任务先占到线程池；指南包含天气/大气网络请求，
        # 提前加载会和场景计算抢 2 个后台线程，表现为星图迟迟不出。
        if self._sidebar_panel is not None:
            safe_single_shot(1200, self._guide_delay_elapsed)

    def _guide_host_available(self):
        # 侧栏属于主窗口，与星空页的 Qt 生命周期相互独立。
        return isValid(self) and self._sidebar_panel is not None and isValid(self._sidebar_panel)

    @staticmethod
    def _guide_request_key():
        return (round(float(config.latitude), 3), round(float(config.longitude), 3),
                getattr(config, "utc_offset_minutes", None),
                config.light_pollution, int(site_now().timestamp() // 900))

    def _guide_delay_elapsed(self):
        self._guide_ready_to_load = True
        self._load_guide_async()

    def _load_guide_async(self):
        if (not self._guide_host_available() or config.is_pro or self._guide_loading
                or not getattr(self, "_guide_ready_to_load", False)):
            return
        key = self._guide_request_key()
        if self._guide_panel is not None and self._guide_key == key:
            return
        self._guide_loading = True
        from app.core.background_worker import run_in_background
        run_in_background(
            get_tonight_guide,
            on_finished=lambda data, k=key: self._on_guide_loaded(data, k),
            on_error=self._on_guide_error)

    def _on_guide_error(self, _err):
        self._guide_loading = False
        # 不能因为一次网络失败永久关闭指南；指数退避重试。
        if self._guide_host_available() and self._guide_ready_to_load and not config.is_pro:
            self._guide_retry += 1
            delay = min(60, 5 * (2 ** max(0, self._guide_retry - 1)))
            safe_single_shot(int(delay * 1000), self._load_guide_async)

    def _on_guide_loaded(self, guide_data, key=None):
        self._guide_loading = False
        self._guide_ready_to_load = False
        if not self._guide_host_available():
            return
        if key is not None and key != self._guide_request_key():
            # 请求期间坐标/日期变了，丢弃旧地点的指南。
            self._guide_ready_to_load = True
            safe_single_shot(0, self._load_guide_async)
            return
        self._guide_retry = 0
        if not guide_data:
            return
        card = CollapsibleCard("🌟 今晚观星指南", self._sidebar_panel.parentWidget())
        panel = GuidePanel(guide_data, card)
        panel.goto_signal.connect(self._on_guide_goto)
        card.content_layout().addWidget(panel)
        if self._guide_card is not None:
            self._guide_card.hide()
            self._guide_card.deleteLater()
        self._sidebar_panel.insertWidget(0, card)
        card.setVisible(not config.is_pro)
        self._guide_card = card
        self._guide_panel = panel
        self._guide_key = key or self._guide_request_key()

    def _on_guide_goto(self, target):
        chart = self.star_chart
        kind = target.get("type")
        if kind == "moon":
            position = chart._moon
            visible = chart._show_sun_moon
        elif kind in ("planet", "star"):
            bodies = chart._planets if kind == "planet" else chart._stars
            position = next((body for body in bodies
                             if body["name"] == target.get("body_name")
                             and not body.get("synthetic")), None)
            visible = chart._show_planets if kind == "planet" else chart._show_stars
        else:
            return
        if not visible:
            message = "请先开启该天体的星图图层。"
        elif not position or position["altitude"] <= 0:
            message = "此目标在当前星图中尚不可见，可切换到今晚的模拟时间查看。"
        else:
            chart.guide_goto(position["altitude"], position["azimuth"])
            message = ""
        self._guide_panel.set_goto_message(message)

    def _build_header(self, parent):
        header = QFrame()
        header.setStyleSheet(f"background: {Theme.BG_SECONDARY}; border-bottom: 1px solid {Theme.DIVIDER};")
        self._header_frame = header

        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(28, 8, 28, 8)
        header_layout.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setSpacing(16)

        title = QLabel("🌌 实时星空")
        title.setFont(Theme.h1())
        title.setStyleSheet(f"color: {Theme.TEXT_PRIMARY};")
        top_row.addWidget(title)

        self.subtitle = QLabel()
        self.subtitle.setFont(Theme.body())
        self.subtitle.setStyleSheet(f"color: {Theme.TEXT_SECONDARY};")
        # 允许压缩：否则长日期/模拟标记会把整个星空页最小宽度顶到 1100+
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top_row.addWidget(self.subtitle)
        top_row.addStretch()

        # 徽标文字过长会把 SkyView 最小宽度顶到 892px，超过最小窗口(1100)减侧栏后的
        # 可用宽度，导致顶栏在最小尺寸下被挤压/裁切。详情改用 tooltip 承载。
        self.pro_badge = StatusPill("🔬 专业模式", Theme.ACCENT)
        self.pro_badge.setToolTip("双击刷新 · RA/Dec 网格 · DSO 深空天体")
        self.pro_badge.setVisible(config.is_pro)
        top_row.addWidget(self.pro_badge)

        self.export_btn = QPushButton("📋 导出日志")
        self.export_btn.setStyleSheet(f"""
            QPushButton {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_SECONDARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 6px;
                padding: 4px 12px; font-size: 11px;
            }}
            QPushButton:hover {{ border: 1px solid {Theme.STAR_GOLD}; color: {Theme.STAR_GOLD}; }}
        """)
        self.export_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_btn.clicked.connect(self._export_log)
        self.export_btn.setVisible(config.is_pro)
        top_row.addWidget(self.export_btn)

        header_layout.addLayout(top_row)

        device_row = QHBoxLayout()
        device_row.setSpacing(6)

        device_label = QLabel("观星设备:")
        device_label.setFont(Theme.caption())
        device_label.setStyleSheet(f"color: {Theme.TEXT_MUTED};")
        device_row.addWidget(device_label)

        self.device_group = QButtonGroup()
        self.device_group.setExclusive(True)
        selected_device = max(0, min(len(DEVICE_CONFIGS) - 1,
                                     int(getattr(config, "device_index", 0) or 0)))
        for i, dc in enumerate(DEVICE_CONFIGS):
            btn = DeviceButton(dc)
            btn.setStyleSheet(self._device_btn_style(False))
            if i == selected_device:
                btn.setChecked(True)
                btn.setStyleSheet(self._device_btn_style(True))
            btn.clicked.connect(lambda checked, idx=i, b=btn: self._on_device_changed(idx, b))
            self.device_group.addButton(btn, i)
            device_row.addWidget(btn)

        device_row.addStretch()
        header_layout.addLayout(device_row)
        header_layout.addLayout(self._build_projection_time_row())

        self._camera_settings_row = QFrame()
        self._camera_settings_row.setVisible(False)
        cam_layout = QVBoxLayout(self._camera_settings_row)
        cam_layout.setContentsMargins(0, 4, 0, 0)
        cam_layout.setSpacing(0)
        self.camera_panel = CameraPanel()
        self.camera_panel.params_changed.connect(self._on_camera_changed)
        cam_layout.addWidget(self.camera_panel)
        header_layout.addWidget(self._camera_settings_row)

        parent.addWidget(header)

    def _build_projection_time_row(self):
        modes = QHBoxLayout()
        modes.setSpacing(5)
        self.dome_btn = QPushButton("AR 球幕")
        self.map_btn = QPushButton("平面星图")
        self.map_btn.setToolTip("查看整片天空，选择天顶图或地平全景等投影。")
        self._view_modes = QButtonGroup(self)
        for btn in (self.dome_btn, self.map_btn):
            btn.setCheckable(True)
            btn.setAccessibleName(btn.text())
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(self._small_btn_style() + f"""
                QPushButton:checked {{ background: {Theme.ACCENT}; color: white;
                                       border-color: {Theme.ACCENT}; font-weight: bold; }}
            """)
            self._view_modes.addButton(btn)
            modes.addWidget(btn)

        row = QHBoxLayout()
        row.setSpacing(6)

        self.projection_combo = QComboBox()
        for key, name in PROJECTIONS:
            self.projection_combo.addItem(name, key)
        saved_proj = config.pro_settings.get("sky_projection", "dome")
        self._last_map = saved_proj if saved_proj != "dome" else "zenith"
        self._dome_view = None
        self.projection_combo.setCurrentIndex(
            PROJECTION_KEYS.index(saved_proj) if saved_proj in PROJECTION_KEYS else 0)
        self.projection_combo.setAccessibleName("星图投影")
        self.projection_combo.setToolTip("选择平面星图投影")
        self.projection_combo.setStyleSheet(self._combo_style())
        self.projection_combo.currentIndexChanged.connect(self._on_projection_changed)
        modes.addWidget(self.projection_combo)
        self.dome_btn.clicked.connect(lambda: self._select_projection("dome"))
        self.map_btn.clicked.connect(lambda: self._select_projection(self._last_map))

        self.view_3d_btn = QPushButton("天顶图加速")
        self.view_3d_btn.setStyleSheet(self._small_btn_style())
        self.view_3d_btn.clicked.connect(self._restore_3d_view)
        modes.addWidget(self.view_3d_btn)
        self.dome_hint = QLabel("左键拖动环顾 · 滚轮缩放 · 双击识别")
        self.dome_hint.setFont(Theme.caption())
        self.dome_hint.setStyleSheet(f"color: {Theme.TEXT_SECONDARY};")
        modes.addWidget(self.dome_hint)
        modes.addStretch()

        time_label = QLabel("时间")
        time_label.setFont(Theme.caption())
        time_label.setStyleSheet(f"color: {Theme.TEXT_MUTED};")
        row.addWidget(time_label)

        self.time_back_btn = QPushButton("−1h")
        self.time_back_btn.setToolTip("退后一小时")
        self.time_back_btn.setStyleSheet(self._small_btn_style())
        self.time_back_btn.clicked.connect(lambda: self._on_step_time(-3600))
        row.addWidget(self.time_back_btn)

        self.play_btn = QPushButton("▶ 模拟")
        self.play_btn.setToolTip("暂停/继续时间模拟；模拟时卫星与航空器会隐藏")
        self.play_btn.setStyleSheet(self._small_btn_style())
        self.play_btn.clicked.connect(self._on_play_pause)
        row.addWidget(self.play_btn)

        self.time_fwd_btn = QPushButton("+1h")
        self.time_fwd_btn.setToolTip("前进一小时")
        self.time_fwd_btn.setStyleSheet(self._small_btn_style())
        self.time_fwd_btn.clicked.connect(lambda: self._on_step_time(3600))
        row.addWidget(self.time_fwd_btn)

        self.speed_combo = QComboBox()
        for mult in (1, 60, 600, 3600):
            self.speed_combo.addItem(f"{mult}×", mult)
        self.speed_combo.setCurrentIndex(2)
        self.speed_combo.setToolTip("模拟速度：每秒推进的仿真秒数")
        self.speed_combo.setStyleSheet(self._combo_style())
        self.speed_combo.currentIndexChanged.connect(self._on_speed_changed)
        row.addWidget(self.speed_combo)

        self.now_btn = QPushButton("现在")
        self.now_btn.setToolTip("回到实时")
        self.now_btn.setStyleSheet(self._small_btn_style())
        self.now_btn.clicked.connect(self._on_now_clicked)
        row.addWidget(self.now_btn)

        self.time_label = QLabel("实时")
        self.time_label.setFont(Theme.caption())
        self.time_label.setStyleSheet(f"color: {Theme.TEXT_SECONDARY};")
        row.addWidget(self.time_label)
        row.addStretch()
        self._view_toolbar = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self._view_toolbar.setSpacing(4)
        self._view_toolbar.addLayout(modes)
        self._view_toolbar.addLayout(row)
        return self._view_toolbar

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_view_toolbar"):
            direction = (QBoxLayout.Direction.LeftToRight if event.size().width() >= 920
                         else QBoxLayout.Direction.TopToBottom)
            self._view_toolbar.setDirection(direction)

    def _select_projection(self, key):
        self.projection_combo.setCurrentIndex(self.projection_combo.findData(key))
        self.star_chart.setFocus(Qt.FocusReason.OtherFocusReason)

    def _small_btn_style(self):
        return f"""
            QPushButton {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_SECONDARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 5px;
                padding: 2px 9px; font-size: 11px;
            }}
            QPushButton:hover {{ border: 1px solid {Theme.ACCENT}; color: {Theme.ACCENT}; }}
        """

    def _combo_style(self):
        return f"""
            QComboBox {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_SECONDARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 5px;
                padding: 2px 8px; font-size: 11px; min-width: 76px;
            }}
            QComboBox:hover {{ border: 1px solid {Theme.ACCENT}; }}
            QComboBox QAbstractItemView {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_PRIMARY};
                selection-background-color: {Theme.ACCENT};
            }}
        """

    def _connect_chart_signals(self):
        self.star_chart.scene_ready.connect(self._on_scene_ready)
        try:
            self.star_chart.time_changed.connect(self._on_chart_time_changed)
        except Exception:
            pass

    def _on_scene_ready(self):
        if self.sender() is self.star_chart:
            self._refresh_info()
            self.scene_ready.emit()

    def _ensure_2d_chart(self):
        chart = getattr(self, "star_chart", None)
        if chart is None or isinstance(chart, StarChart):
            return
        if (not isinstance(chart, ProjectedSkyChart) or config.pro_settings.get("night_vision")
                or config.pro_settings.get("sky_projection") != "dome"):
            self._do_fallback_to_2d()

    def _new_gpu_dome(self):
        if (self._gl_failed or not config.pro_settings.get("gl_renderer", True)
                or config.pro_settings.get("night_vision")
                or QGuiApplication.platformName() in ("offscreen", "minimal")):
            return None
        try:
            from app.widgets.gpu_sky_chart import GpuSkyChart
            chart = GpuSkyChart(scene=self._scene)
        except Exception:
            self._gl_failed = True
            traceback.print_exc()
            return None
        chart.gl_init_failed.connect(self._fallback_to_2d)
        return chart

    def _ensure_dome_chart(self):
        if getattr(self.star_chart, "uses_gpu_dome", False):
            return
        chart = self._new_gpu_dome()
        if chart is not None:
            chart.set_projection("dome", refresh=False)
            self._replace_chart(chart)
        else:
            self._ensure_2d_chart()

    def _ensure_gl_chart(self, force=False):
        """在天顶投影下把 2D 控件换回 GL 3D；投影/模拟造成的 2D 不会永久锁死。"""
        if config.pro_settings.get("night_vision", False):
            return
        if config.pro_settings.get("sky_projection", "zenith") != "zenith":
            return
        if not config.pro_settings.get("gl_renderer", False):
            return
        if force:
            self._gl_failed = False
        if getattr(self, "_gl_failed", False):
            return
        try:
            from app.widgets.gl_hybrid_chart import GLHybridChart
        except Exception:
            self._gl_failed = True
            return
        old = getattr(self, "star_chart", None)
        if old is None or isinstance(old, GLHybridChart):
            return
        if getattr(old, "is_simulating", lambda: False)():
            return
        try:
            new = GLHybridChart(scene=self._scene)
        except Exception:
            self._gl_failed = True
            traceback.print_exc()
            return
        new.gl_init_failed.connect(self._fallback_to_2d)
        new._upload_pending = True
        self._replace_chart(new)

    def _replace_chart(self, new):
        from app.api.system_monitor import set_star_chart_ref

        old = self.star_chart
        center = old.view_center()
        new.resize(old.size())
        for attr in ("_stars", "_planets", "_sun", "_moon", "_satellites", "_aircraft",
                     "_dsos", "_minor", "_const_lines", "_dso_visibility",
                     "_device_index", "_device_config",
                     "_scene_observed_at", "_scene_latitude", "_scene_longitude"):
            setattr(new, attr, getattr(old, attr, None))
        shared_projection = isinstance(old, ProjectedSkyChart) and isinstance(new, ProjectedSkyChart)
        same_view = shared_projection and new.projection() == old.projection()
        if shared_projection:
            for key in ("_sim_dt", "_sim_speed", "_last_sim_speed", "_sim_last_tick", "_sim_last_refresh"):
                setattr(new, key, getattr(old, key))
        if same_view:
            new._dome_alt, new._dome_az = old._dome_alt, old._dome_az
            new._view_offset = QPointF(old._view_offset)
        if same_view or getattr(new, "_projection", "") != "dome":
            new._view_scale = old._view_scale
        for key in ("stars", "planets", "sun_moon", "satellites", "aircraft", "minor",
                    "dso", "dso_nebula", "dso_cluster", "dso_galaxy", "constellations"):
            new.set_show(key, getattr(old, f"_show_{key}"))
        new.set_camera_fov(old._camera_fov)
        new._fov_center = QPointF(old._fov_center)
        if center and not same_view and getattr(new, "_projection", "") != "dome":
            new.set_look_direction(center["altitude"], center["azimuth"])
        if old._selected_obj:
            new._toggle_selection(dict(old._selected_obj))
        idx = self._chart_layout.indexOf(old)
        # 先注销旧控件，避免 deleteLater 前的异步结果覆盖共享场景。
        old.retire()
        old.hide()
        self._chart_layout.removeWidget(old)
        self.star_chart = new
        self._connect_chart_signals()
        self._chart_layout.insertWidget(idx, new, 1)
        new.setFocus(Qt.FocusReason.OtherFocusReason)
        set_star_chart_ref(new)
        old.deleteLater()
        # Projected widgets schedule their first refresh after the state transfer.
        if not isinstance(new, ProjectedSkyChart):
            new.refresh()
        self._update_renderer_status()

    def _maybe_restore_gl(self):
        if getattr(self, "_gl_failed", False):
            return
        if config.pro_settings.get("sky_projection") == "dome":
            self._ensure_dome_chart()
            return
        chart = getattr(self, "star_chart", None)
        if chart is not None and hasattr(chart, "is_simulating") and chart.is_simulating():
            return
        self._ensure_gl_chart()

    def _on_projection_changed(self, _index=None):
        key = self.projection_combo.currentData()
        if not key:
            return
        previous = config.pro_settings.get("sky_projection")
        if previous == "dome" and hasattr(self, "star_chart"):
            center = self.star_chart.view_center()
            if center:
                self._dome_view = (center, self.star_chart._view_scale)
        if key != "dome":
            self._last_map = key
        config.pro_settings["sky_projection"] = key
        if hasattr(self, "star_chart"):
            if key == "dome":
                self._ensure_dome_chart()
            elif key != "zenith":
                self._ensure_2d_chart()
            else:
                self._maybe_restore_gl()
            if hasattr(self.star_chart, "set_projection"):
                self.star_chart.set_projection(key)
            if key == "dome" and self._dome_view is not None:
                center, self.star_chart._view_scale = self._dome_view
                self.star_chart.set_look_direction(center["altitude"], center["azimuth"])
            self._update_renderer_status()
        try:
            config.save()
        except Exception:
            pass

    def _on_play_pause(self):
        if not hasattr(self, "star_chart"):
            return
        self._ensure_2d_chart()
        chart = self.star_chart
        if not hasattr(chart, "is_simulating"):
            return
        if not chart.is_simulating():
            chart.set_time_speed(float(self.speed_combo.currentData()))
        elif chart.sim_speed() > 0:
            chart.pause_time()
        else:
            chart.resume_time()

    def _on_step_time(self, seconds):
        if not hasattr(self, "star_chart"):
            return
        self._ensure_2d_chart()
        chart = self.star_chart
        if hasattr(chart, "step_time"):
            chart.step_time(seconds)

    def _on_speed_changed(self, _index=None):
        if not hasattr(self, "star_chart"):
            return
        chart = self.star_chart
        if hasattr(chart, "is_simulating") and chart.is_simulating():
            speed = float(self.speed_combo.currentData())
            if chart.sim_speed() > 0:
                chart.set_time_speed(speed)
            else:
                chart._last_sim_speed = speed

    def _restore_3d_view(self):
        if config.pro_settings.get("night_vision", False):
            return
        config.pro_settings["sky_projection"] = "zenith"
        self._last_map = "zenith"
        config.pro_settings["gl_renderer"] = True
        try:
            config.save()
        except Exception:
            pass
        idx = self.projection_combo.findData("zenith")
        if idx >= 0:
            self.projection_combo.blockSignals(True)
            self.projection_combo.setCurrentIndex(idx)
            self.projection_combo.blockSignals(False)
        self._gl_failed = False
        if hasattr(self.star_chart, "is_simulating") and self.star_chart.is_simulating():
            self.star_chart.reset_time()
        self._ensure_gl_chart(force=True)
        if isinstance(self.star_chart, ProjectedSkyChart):
            self.star_chart.set_projection("zenith")
        self._update_renderer_status()
        self._refresh_info()

    def _on_now_clicked(self):
        if hasattr(self, "star_chart") and hasattr(self.star_chart, "reset_time"):
            self.star_chart.reset_time()
            # 让卫星/航班侧栏立即从“模拟中”恢复为实时数据
            self._last_sat_update = 0
            self._last_ac_update = 0
            # 时间模拟强制使用 2D；回到实时后若设置允许，恢复 3D 天顶视图。
            safe_single_shot(0, self._maybe_restore_gl)

    def _on_chart_time_changed(self, payload):
        source = self.sender()
        if source is not None and source is not self.star_chart:
            return
        try:
            dt = payload.get("dt") or site_now()
            speed = float(payload.get("speed") or 0)
            if payload.get("simulating"):
                state = "暂停" if speed <= 0 else f"{speed:g}×"
                self.time_label.setText(f"模拟 {dt.strftime('%m-%d %H:%M:%S')} · {state}")
                self.play_btn.setText("⏸ 暂停" if speed > 0 else "▶ 继续")
            else:
                self.time_label.setText("实时")
                self.play_btn.setText("▶ 模拟")
        except Exception:
            pass

    def _device_btn_style(self, active):
        if active:
            return f"""
                QPushButton {{
                    background: {Theme.ACCENT}; color: white; border: none;
                    border-radius: 6px; padding: 4px 12px; font-size: 11px;
                    font-weight: bold;
                }}
            """
        return f"""
            QPushButton {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_SECONDARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 6px;
                padding: 4px 12px; font-size: 11px;
            }}
            QPushButton:hover {{
                border: 1px solid {Theme.ACCENT}; color: {Theme.ACCENT};
            }}
        """

    def _on_device_changed(self, idx, btn):
        for b in self.device_group.buttons():
            b.setStyleSheet(self._device_btn_style(b is btn))
        is_camera = bool(DEVICE_CONFIGS[idx].get("is_camera"))
        config.device_index = int(idx)
        config.save()
        self.star_chart.set_device(idx)
        # 相机参数面板只在专业模式开放；新手模式即使选了相机设备也不弹出。
        self._camera_settings_row.setVisible(is_camera and config.is_pro)
        if is_camera and config.is_pro:
            self.star_chart.set_camera_fov(self.camera_panel.current_params())
        else:
            self.star_chart.set_camera_fov(None)
        self._refresh_info()

    def _build_camera_panel(self, parent):
        sp = self._sidebar_panel
        if sp is None:
            return

        self.sat_card = CollapsibleCard("🛰 卫星实时追踪")
        self.sat_info = QLabel("正在获取TLE数据...")
        self.sat_info.setFont(Theme.caption())
        self.sat_info.setStyleSheet(f"color: {Theme.TEXT_SECONDARY};")
        self.sat_info.setWordWrap(True)
        self.sat_card.content_layout().addWidget(self.sat_info)
        self.sat_pass_info = QLabel("")
        self.sat_pass_info.setFont(Theme.caption())
        self.sat_pass_info.setStyleSheet(f"color: {Theme.TEXT_MUTED};")
        self.sat_pass_info.setWordWrap(True)
        self.sat_card.content_layout().addWidget(self.sat_pass_info)
        sp.addWidget(self.sat_card)
        sp.addSpacing(4)

        self.dso_card = CollapsibleCard("🌀 深空目标 · 按星图时刻筛选")
        fr = QHBoxLayout()
        fr.setSpacing(3)
        fl1 = QLabel("亮≤"); fl1.setFont(Theme.tiny()); fl1.setStyleSheet(f"color:{Theme.TEXT_MUTED};")
        fr.addWidget(fl1)
        self.dso_mag_spin = QSpinBox()
        self.dso_mag_spin.setRange(1, 99); self.dso_mag_spin.setValue(config.pro_settings.get("dso_max_mag", 99)); self.dso_mag_spin.setFixedWidth(38)
        self.dso_mag_spin.setStyleSheet(f"QSpinBox{{background:{Theme.BG_CARD};color:{Theme.TEXT_PRIMARY};border:1px solid {Theme.DIVIDER};border-radius:4px;padding:0px 2px;font-size:8px;}}")
        fr.addWidget(self.dso_mag_spin)
        fl2 = QLabel("高≥"); fl2.setFont(Theme.tiny()); fl2.setStyleSheet(f"color:{Theme.TEXT_MUTED};")
        fr.addWidget(fl2)
        self.dso_alt_spin = QSpinBox()
        self.dso_alt_spin.setRange(0, 90); self.dso_alt_spin.setValue(config.pro_settings.get("dso_min_alt", 30)); self.dso_alt_spin.setSuffix("°")
        self.dso_alt_spin.setFixedWidth(40)
        self.dso_alt_spin.setStyleSheet(f"QSpinBox{{background:{Theme.BG_CARD};color:{Theme.TEXT_PRIMARY};border:1px solid {Theme.DIVIDER};border-radius:4px;padding:0px 2px;font-size:8px;}}")
        fr.addWidget(self.dso_alt_spin)
        # 筛选条件同时驱动星图渲染（不只是侧边栏列表）
        self.dso_mag_spin.valueChanged.connect(self._on_dso_filter_changed)
        self.dso_alt_spin.valueChanged.connect(self._on_dso_filter_changed)
        filter_btn = QPushButton("刷新")
        filter_btn.setFixedHeight(18)
        filter_btn.setStyleSheet(f"QPushButton{{background:{Theme.ACCENT};color:white;border:none;border-radius:3px;padding:0px 5px;font-size:8px;font-weight:bold;}}QPushButton:hover{{background:{Theme.ACCENT_DEEP};}}")
        filter_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        filter_btn.clicked.connect(self._refresh_dso_list)
        fr.addWidget(filter_btn)
        fr.addStretch()
        self.dso_card.content_layout().addLayout(fr)
        self.dso_list_label = QLabel("点击「刷新」获取目标")
        self.dso_list_label.setFont(Theme.caption())
        self.dso_list_label.setStyleSheet(f"color:{Theme.TEXT_MUTED};")
        self.dso_list_label.setWordWrap(True)
        self.dso_card.content_layout().addWidget(self.dso_list_label)
        sp.addWidget(self.dso_card)
        sp.addSpacing(4)

        self.ac_card = CollapsibleCard("✈ ADS-B 航空器追踪")
        ac_layout = QVBoxLayout()
        ac_layout.setSpacing(4)
        ac_top = QHBoxLayout()
        ac_top.setSpacing(4)
        self.ac_label = QLabel("正在获取航班数据...")
        self.ac_label.setFont(Theme.tiny())
        self.ac_label.setStyleSheet(f"color:{Theme.TEXT_SECONDARY};")
        self.ac_label.setWordWrap(True)
        ac_top.addWidget(self.ac_label, 1)
        self.ac_refresh_btn = QPushButton("↻")
        self.ac_refresh_btn.setFixedSize(22, 22)
        self.ac_refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ac_refresh_btn.setStyleSheet(f"""
            QPushButton {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_SECONDARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 4px;
                font-size: 12px; font-weight: bold;
            }}
            QPushButton:hover {{ background: {Theme.ACCENT_DIM}; color: {Theme.TEXT_PRIMARY}; }}
        """)
        self.ac_refresh_btn.clicked.connect(self._force_refresh_aircraft)
        ac_top.addWidget(self.ac_refresh_btn)
        self.ac_card.content_layout().addLayout(ac_top)
        sp.addWidget(self.ac_card)
        sp.addSpacing(4)

        # ── 大气质量卡片 ──
        self.atmos_card = CollapsibleCard("🌬️ 大气宁静度 · 实时估算")
        self.atmos_card.setVisible(False)
        atmos_layout = QVBoxLayout()
        atmos_layout.setSpacing(4)
        atmos_top = QHBoxLayout()
        self.atmos_seeing_label = QLabel("--")
        self.atmos_seeing_label.setFont(Theme.font(11, bold=True))
        self.atmos_seeing_label.setStyleSheet(f"color: {Theme.ACCENT};")
        atmos_top.addWidget(self.atmos_seeing_label)
        self.atmos_rating_label = QLabel("")
        self.atmos_rating_label.setFont(Theme.font(9))
        atmos_top.addWidget(self.atmos_rating_label)
        atmos_top.addStretch()
        self.atmos_refresh_btn = QPushButton("↻")
        self.atmos_refresh_btn.setFixedSize(24, 24)
        self.atmos_refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.atmos_refresh_btn.setStyleSheet(f"""
            QPushButton {{ background: {Theme.BG_CARD}; color: {Theme.TEXT_SECONDARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 4px; font-size: 13px; font-weight: bold; }}
            QPushButton:hover {{ background: {Theme.ACCENT_DIM}; color: {Theme.TEXT_PRIMARY}; }}
        """)
        self.atmos_refresh_btn.clicked.connect(self._refresh_atmosphere)
        atmos_top.addWidget(self.atmos_refresh_btn)
        atmos_layout.addLayout(atmos_top)

        self.atmos_detail = QLabel("")
        self.atmos_detail.setFont(Theme.font(9))
        self.atmos_detail.setStyleSheet(f"color: {Theme.TEXT_MUTED};")
        self.atmos_detail.setWordWrap(True)
        atmos_layout.addWidget(self.atmos_detail)

        self.atmos_chart = SeeingChart()
        atmos_layout.addWidget(self.atmos_chart)

        self.atmos_advice = QLabel("")
        self.atmos_advice.setFont(Theme.font(10, bold=True))
        self.atmos_advice.setWordWrap(True)
        atmos_layout.addWidget(self.atmos_advice)

        self.atmos_card.content_layout().addLayout(atmos_layout)
        sp.addWidget(self.atmos_card)

        self._atmos_timer = QTimer(self)
        self._atmos_timer.setInterval(300000)
        self._atmos_timer.timeout.connect(self._refresh_atmos_if_due)

    def _refresh_atmos_if_due(self):
        if not hasattr(self, "atmos_card") or not self.isVisible() or not config.is_pro:
            return
        if self._atmos_loaded:
            site, stamp = self._atmos_loaded
            if site == self._site_key() and monotonic() - stamp < 300:
                return
        self._refresh_atmosphere()

    def _refresh_atmosphere(self):
        # 大气宁静度卡片只在专业模式显示；新手模式下定时器不应继续发网络请求。
        if not config.is_pro or not isValid(self):
            return
        from app.core.background_worker import run_in_background
        from app.api.atmosphere_api import get_atmosphere_forecast
        self._atmos_request += 1
        request = self._atmos_request
        site = self._site_key()
        self._atmos_loaded = site, monotonic()

        def finish(data):
            if request == self._atmos_request and not config.is_pro:
                self._atmos_loaded = None
                return
            if (request == self._atmos_request and isValid(self) and isValid(self.atmos_card)
                    and site == self._site_key() and config.is_pro):
                self._on_atmos_done(data)
                if not isinstance(data, dict) or not data.get("current"):
                    self._atmos_loaded = None

        run_in_background(get_atmosphere_forecast, on_finished=finish, on_error=lambda err: finish(None))

    def _on_atmos_done(self, data):
        try:
            cur = data.get("current") if isinstance(data, dict) else None
            hourly = data.get("hourly", []) if isinstance(data, dict) else []
            self.atmos_chart.set_data(hourly)
            forecast_note = "曲线按 Open-Meteo 逐小时天气估算视宁度（角秒），数值越小越好。"
            if not isinstance(cur, dict) or not cur:
                self.atmos_seeing_label.setText("暂无数据")
                self.atmos_rating_label.clear()
                self.atmos_detail.clear()
                self.atmos_advice.setText(forecast_note if hourly else "")
                return
            self.atmos_seeing_label.setText(f'{cur.get("seeing", "--")}"')
            color = cur.get("rating_color", "warning")
            color_map = {"success": Theme.SUCCESS, "warning": Theme.WARNING, "danger": Theme.DANGER}
            c = color_map.get(color, Theme.WARNING)
            self.atmos_rating_label.setStyleSheet(f"color: {c}; font-weight: bold; font-size: 11px;")
            self.atmos_rating_label.setText(
                f'{cur.get("rating_icon", "")} {cur.get("rating_label", "--")}'.strip()
            )
            self.atmos_detail.setText(
                f'🌡️ {cur.get("temp", "--")}°C  💧 {cur.get("humidity", "--")}%  '
                f'💨 {cur.get("wind_speed", "--")}m/s  ☁️ {cur.get("cloud_pct", "--")}%'
                f'  {cur.get("source", "")}'
            )
            advice_lines = cur.get("advice", [])
            advice_text = "\n".join(str(a) for a in advice_lines) if isinstance(advice_lines, list) else ""
            advice_text = (advice_text + "\n" + (forecast_note if hourly else "逐小时预报暂无数据。")).strip()
            self.atmos_advice.setText(advice_text)
        except RuntimeError:
            # 控件的 C++ 对象已析构（视图切换 / 关闭窗口时回调才到达）：
            # 兜底分支若再去 setText 会二次抛错，这里必须直接放弃。
            return
        except Exception:
            traceback.print_exc()
            try:
                self.atmos_seeing_label.setText("--")
            except RuntimeError:
                pass

    def _force_refresh_aircraft(self):
        self._update_aircraft_info(force=True)

    @staticmethod
    def _site_key():
        return config.latitude, config.longitude, config.utc_offset_minutes

    def _live_sidebar_active(self, site):
        return (isValid(self) and config.is_pro and self._site_key() == site
                and not getattr(self.star_chart, "is_simulating", lambda: False)())

    def _on_camera_changed(self, params):
        if hasattr(self.star_chart, 'set_camera_fov'):
            self.star_chart.set_camera_fov(params)

    def _build_chart(self, parent):
        # 保存布局引用，供运行时 GL 初始化失败回退时替换 widget 使用
        self._chart_layout = parent
        proj = config.pro_settings.get("sky_projection", "dome")
        use_gl = (config.pro_settings.get("gl_renderer", False) and proj == "zenith"
                  and not config.pro_settings.get("night_vision", False))
        if use_gl:
            try:
                from app.widgets.gl_hybrid_chart import GLHybridChart
                self.star_chart = GLHybridChart(scene=self._scene)
                self.star_chart.gl_init_failed.connect(self._fallback_to_2d)
            except Exception:
                self._gl_failed = True
                self.star_chart = StarChart(scene=self._scene)
        else:
            chart = self._new_gpu_dome() if proj == "dome" else None
            self.star_chart = chart if chart is not None else StarChart(scene=self._scene)
        selected_device = max(0, min(len(DEVICE_CONFIGS) - 1,
                                     int(getattr(config, "device_index", 0) or 0)))
        self.star_chart._device_index = selected_device
        self.star_chart._device_config = DEVICE_CONFIGS[selected_device]
        if (selected_device == len(DEVICE_CONFIGS) - 1
                and hasattr(self, "camera_panel")):
            self.star_chart.set_camera_fov(self.camera_panel.current_params())
        if hasattr(self.star_chart, "set_projection"):
            self.star_chart.set_projection(proj, refresh=False)
        parent.addWidget(self.star_chart, 1)
        self._connect_chart_signals()
        self._update_renderer_status()

    def _fallback_to_2d(self):
        source = self.sender()
        if source is not self.star_chart:
            return

        def apply_fallback():
            if source is not self.star_chart:
                return
            self._gl_failed = True
            self._do_fallback_to_2d()

        safe_single_shot(0, apply_fallback)

    def _do_fallback_to_2d(self):
        if isinstance(self.star_chart, StarChart):
            return
        new = StarChart(scene=self._scene)
        new.set_projection(config.pro_settings.get("sky_projection", "dome"), refresh=False)
        self._replace_chart(new)

    def _update_renderer_status(self):
        if not hasattr(self, "star_chart"):
            return
        is_2d = isinstance(self.star_chart, ProjectedSkyChart)
        projection = self.projection_combo.currentData()
        dome = projection == "dome"
        self.dome_btn.setChecked(dome)
        self.map_btn.setChecked(not dome)
        self.dome_hint.setVisible(dome)
        if dome:
            backend = "OpenGL 硬件加速" if getattr(self.star_chart, "uses_gpu_dome", False) else "软件绘制"
            self.dome_btn.setToolTip(f"当前使用{backend}。按住左键拖动，滚轮缩放，双击天体查看详情。")
        else:
            self.dome_btn.setToolTip("切换到球幕天空，按住左键环顾观测点上空。")
        self.projection_combo.setVisible(not dome)
        night = config.pro_settings.get("night_vision", False)
        self.view_3d_btn.setVisible(projection == "zenith" and is_2d and not night)
        self.view_3d_btn.setEnabled(not night)
        self.view_3d_btn.setText("启用天顶图加速" if is_2d else "天顶图加速已开启")
        if night:
            tip = "红光夜视期间使用 2D 星图。"
        elif self._gl_failed:
            tip = "OpenGL 初始化失败，当前使用普通天顶图。点击可重试加速。"
        elif is_2d:
            tip = "使用 OpenGL 加速天顶图并回到实时观测。"
        else:
            tip = "当前已启用 OpenGL 天顶图加速，可拖动、缩放或使用方向键转向。"
        self.view_3d_btn.setToolTip(tip)

    def _build_info_bar(self, parent):
        bar = QFrame()
        bar.setFixedHeight(48)
        bar.setStyleSheet(f"background: {Theme.BG_SECONDARY}; border-top: 1px solid {Theme.DIVIDER};")
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(28, 0, 28, 0)

        toggles = [
            ("stars", "⭐恒星"), ("planets", "🪐行星"), ("sun_moon", "☀️日月"),
            ("satellites", "🛰卫星"), ("aircraft", "✈航空器"), ("minor", "☄小行星/彗星"),
            ("constellations", "📐星座线"),
        ]
        dso_toggles = [
            ("dso_nebula", "🌀星云"), ("dso_cluster", "⭐星团"), ("dso_galaxy", "🌌星系"),
        ]

        self._toggle_cbs = {}
        for key, label in toggles + dso_toggles:
            cb = QCheckBox(label)
            cb.setChecked(True)
            cb.setFont(Theme.caption())
            cb.setStyleSheet(f"""
                QCheckBox {{
                    color: {Theme.TEXT_SECONDARY}; spacing: 3px; font-size: 10px;
                }}
                QCheckBox::indicator {{
                    width: 12px; height: 12px; border-radius: 3px;
                    border: 1px solid rgba(107,142,255,0.40);
                    background: {Theme.BG_CARD};
                }}
                QCheckBox::indicator:checked {{
                    background: {Theme.ACCENT}; border: 1px solid {Theme.ACCENT};
                }}
                QCheckBox:hover {{ color: {Theme.TEXT_PRIMARY}; }}
            """)
            cb.toggled.connect(lambda checked, k=key: self.star_chart.set_show(k, checked))
            bar_layout.addWidget(cb)
            bar_layout.addSpacing(8)
            self._toggle_cbs[key] = cb

        bar_layout.addStretch()

        self.star_count = QLabel()
        self.star_count.setFont(Theme.caption())
        self.star_count.setStyleSheet(f"color: {Theme.TEXT_MUTED};")
        self.star_count.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.star_count.setToolTip("")
        bar_layout.addWidget(self.star_count, 1)

        parent.addWidget(bar)

    def _start_timer(self):
        timer = QTimer(self)
        timer.timeout.connect(self._refresh_info)
        timer.start(3000)
        return timer

    def _refresh_info(self):
        if (not config.is_pro and self._guide_panel is not None and not self._guide_loading
                and self._guide_key != self._guide_request_key()):
            self._guide_ready_to_load = True
            self._load_guide_async()
        now = self.star_chart.current_time() if hasattr(self.star_chart, "current_time") else site_now()
        if getattr(self.star_chart, "is_simulating", lambda: False)():
            self.subtitle.setText(
                f"{config.city_name}  ·  {now.strftime('%Y/%m/%d %H:%M:%S')}  ·  时间模拟")
        else:
            self.subtitle.setText(f"{config.city_name}  ·  {now.strftime('%Y/%m/%d %H:%M:%S')}")
        dc = DEVICE_CONFIGS[self.star_chart._device_index]
        if dc.get("is_camera"):
            fov = self.star_chart._camera_fov
            if fov and fov.get("circular"):
                self.star_count.setText(
                    f"🔭 目镜 {fov.get('magnification', 0):.0f}×  |  "
                    f"FOV {fov['fov_h_deg']:.2f}°  |  出瞳 {fov.get('exit_pupil_mm', 0):.1f}mm")
            elif fov:
                self.star_count.setText(f"📷 相机  |  FOV {fov['fov_h_deg']:.2f}°×{fov['fov_v_deg']:.2f}°")
            else:
                self.star_count.setText(f"📷 相机  |  设置参数以显示取景框")
        else:
            self.star_count.setText(f"设备: {dc['name']}  |  恒星: {len(self.star_chart._stars)} 颗")
        self.star_count.setToolTip(self.star_count.text())
        if config.is_pro and hasattr(self, 'star_chart'):
            self._update_satellite_info()
            self._update_aircraft_info()

    def _update_satellite_info(self):
        if not hasattr(self, 'sat_info'):
            return
        if getattr(self.star_chart, "is_simulating", lambda: False)():
            self.sat_info.setText("🛰 时间模拟中：不显示实时卫星")
            self.sat_pass_info.setText("")
            return
        now = datetime.now()
        if (now.timestamp() - self._last_sat_update) > 60:
            all_sats = self.star_chart._satellites
            sats = [s for s in all_sats if not s.get("synthetic")]
            if not all_sats:
                if now.timestamp() - getattr(self, "_sat_loading_since", now.timestamp()) > 15:
                    self._last_sat_update = now.timestamp()
                    self._cached_sat_lines = "🛰 卫星数据不可用（TLE/星历未就绪）"
                    self._cached_sat_visible = 0
                    self._cached_iss_pass = ""
            elif not sats:
                self._last_sat_update = now.timestamp()
                self._cached_sat_lines = "🛰 TLE 获取失败：卫星位置已隐藏（不显示占位轨迹）"
                self._cached_sat_visible = 0
                self._cached_iss_pass = ""
            if sats:
                self._last_sat_update = now.timestamp()
                visible = [s for s in sats if s.get("altitude", -90) > 0]
                lines = [f"🛰 追踪 {len(sats)} 颗  |  地平线上 {len(visible)} 颗"]
                for s in sats[:3]:
                    alt = s.get("altitude", 0)
                    icon = "↑" if alt > 0 else "↓"
                    lines.append(f"  {s['name']} {icon} A{alt:.0f}° Az{s['azimuth']:.0f}°")
                self._cached_sat_lines = "\n".join(lines)
                self._cached_sat_visible = len(visible)

                try:
                    sats = [s for s in self.star_chart._satellites
                            if not s.get("synthetic")]
                    iss_current = None
                    for s in sats:
                        if s.get("norad") == 25544:
                            iss_current = s
                            break
                    if iss_current and iss_current.get("altitude", -90) > 0:
                        alt_now = iss_current["altitude"]
                        az_now = iss_current["azimuth"]
                        self._cached_iss_pass = (
                            f"🛸 ISS 正在过境  Alt {alt_now:.0f}°  Az {az_now:.0f}°"
                        )
                    else:
                        self._fetch_iss_pass()
                except Exception:
                    pass

        # 刷新 UI（始终执行，不在 _fetch_iss_pass 回调内）
        if hasattr(self, "sat_info"):
            self.sat_info.setText(self._cached_sat_lines)
        if hasattr(self, "sat_pass_info"):
            self.sat_pass_info.setText(self._cached_iss_pass)

    def _fetch_iss_pass(self):
        from app.core.background_worker import run_in_background

        site = self._site_key()
        requested = self._last_sat_update

        def _compute():
            return sky.predict_satellite_passes(25544)

        def _on_done(passes):
            if (requested != self._last_sat_update or not self._live_sidebar_active(site)
                    or not isValid(self.sat_pass_info)):
                return
            try:
                if passes:
                    p = passes[0]
                    self._cached_iss_pass = (
                        f"🛸 ISS下次过境: {p.get('date', '')} {p['start']} 升至 10° → "
                        f"{p['peak']} 最高 {p['max_alt']}° → {p['end']} 降至 10°\n"
                        + {True: "过境中有卫星受日照且太阳低于 −6° 的时段",
                           False: "本次过境未找到同时满足日照与暮光条件的时段",
                           None: "本次日照与暮光条件未知"}[p.get("optical_candidate")]
                    )
                else:
                    self._cached_iss_pass = "暂无未来 24 小时高于 10° 的完整过境预报，请核对轨道数据。"
                if hasattr(self, "sat_pass_info"):
                    self.sat_pass_info.setText(self._cached_iss_pass)
            except Exception:
                pass

        run_in_background(_compute, on_finished=_on_done, on_error=lambda e: None)

    def set_pointing(self, alt, az):
        """串口设备指向：把视野中心移到设备给出的 Alt/Az。"""
        if hasattr(self.star_chart, "set_look_direction"):
            self.star_chart.set_look_direction(alt, az)

    def showEvent(self, event):
        super().showEvent(event)
        timer = getattr(self, "_update_timer", None)
        if timer is not None and not timer.isActive():
            timer.start(3000)
        if hasattr(self, "_atmos_timer") and config.is_pro:
            self._atmos_timer.start()

    def hideEvent(self, event):
        timer = getattr(self, "_update_timer", None)
        if timer is not None:
            timer.stop()
        if hasattr(self, "_atmos_timer"):
            self._atmos_timer.stop()
        super().hideEvent(event)

    def on_show(self):
        site = self._site_key()
        if site != self._sidebar_site:
            self._sidebar_site = site
            if self._guide_card is not None and self._guide_key != self._guide_request_key():
                self._guide_card.hide()
            self._last_sat_update = self._last_ac_update = 0
            self._cached_sat_lines = "🛰 加载中..."
            self._cached_iss_pass = ""
            self._sat_loading_since = site_now().timestamp()
            self._cached_ac = "✈ 加载中..."
            if hasattr(self, "dso_list_label"):
                self.dso_list_label.setText("点击「刷新」获取当前观测地的目标")
            if hasattr(self, "atmos_card"):
                self._on_atmos_done(None)
        self._refresh_atmos_if_due()
        # 设置页可能刚改过「自动刷新数据」/「显示 RA/Dec 网格」；返回星空页时应用。
        if hasattr(self.star_chart, "apply_refresh_interval"):
            self.star_chart.apply_refresh_interval()
        self.star_chart.ensure_fresh()
        self._refresh_info()
        if (not config.is_pro
                and (self._guide_ready_to_load or self._guide_panel is not None)
                and (self._guide_panel is None
                     or self._guide_key != self._guide_request_key())):
            self._guide_ready_to_load = True
            self._load_guide_async()

    def on_mode_changed(self, mode):
        changed = getattr(self, "_current_mode", None) != mode
        self._current_mode = mode
        if hasattr(self, "star_chart") and hasattr(self.star_chart, "invalidate_static_cache"):
            self.star_chart.invalidate_static_cache()
        is_pro = mode == "professional"
        self.pro_badge.setVisible(is_pro)
        self.export_btn.setVisible(is_pro)
        is_camera = DEVICE_CONFIGS[self.star_chart._device_index].get("is_camera", False)
        self._camera_settings_row.setVisible(is_pro and is_camera)
        for cb in self._toggle_cbs.values():
            if not is_pro and not cb.isChecked():
                # 新手模式隐藏了图层复选框，不能把专业模式的隐藏状态带过去；
                # 否则用户看不到星却找不到恢复入口。
                cb.setChecked(True)
            cb.setVisible(is_pro)
        if hasattr(self, '_guide_card') and self._guide_card:
            self._guide_card.setVisible(not is_pro)
        if not is_pro and self._guide_panel is None and getattr(self, "_guide_ready_to_load", False):
            self._load_guide_async()
        if hasattr(self, 'sat_card'):
            self.sat_card.setVisible(is_pro)
            if is_pro and not self.star_chart._satellites:
                self._sat_loading_since = site_now().timestamp()
                self._last_sat_update = 0
        if hasattr(self, 'dso_card'):
            self.dso_card.setVisible(is_pro)
        if hasattr(self, 'ac_card'):
            self.ac_card.setVisible(is_pro)
            if is_pro and getattr(self, "_cached_ac", None) == "✈ 加载中...":
                self._last_ac_update = 0
        if hasattr(self, 'atmos_card'):
            self.atmos_card.setVisible(is_pro)
            if is_pro and self.isVisible():
                self._atmos_timer.start()
                self._refresh_atmos_if_due()
            else:
                self._atmos_timer.stop()
        if not is_pro:
            self.star_chart.set_camera_fov(None)
        elif DEVICE_CONFIGS[self.star_chart._device_index].get("is_camera"):
            # 回到专业模式时恢复相机/目镜视场框。
            if hasattr(self, "camera_panel"):
                self.star_chart.set_camera_fov(self.camera_panel.current_params())
        self.star_chart.update()
        if changed and hasattr(self.star_chart, "refresh"):
            # DSO 可见性只在 is_pro=True 时计算；模式切换必须重建场景，
            # 否则要等 10 分钟定时刷新才会出现深空图层。
            self.star_chart.refresh()

    def _on_dso_filter_changed(self, value):
        # 把筛选条件写入配置，并立即让星图重绘。
        # 有效上限 = min(设备星等上限, dso_max_mag)；dso_max_mag 默认为 99（不额外限制，由设备驱动）。
        sender = self.sender()
        if sender is self.dso_mag_spin:
            config.pro_settings["dso_max_mag"] = value
        elif sender is self.dso_alt_spin:
            config.pro_settings["dso_min_alt"] = value
        config.save()
        self._dso_request += 1
        self.dso_list_label.setText("筛选条件已改变，点击「刷新」更新目标")
        if hasattr(self, "star_chart") and self.star_chart is not None:
            if hasattr(self.star_chart, "invalidate_static_cache"):
                self.star_chart.invalidate_static_cache()
            self.star_chart.update()

    def _refresh_dso_list(self):
        from app.core.background_worker import run_in_background
        from app.api.astronomy_api import filter_dso_for_night
        mag_lim = min(self.dso_mag_spin.value(), self.star_chart._device_config["mag_limit"])
        alt_min = self.dso_alt_spin.value()
        user_bortle = {"暗空区": 2, "乡村": 4, "郊区": 6, "城市": 8}.get(config.light_pollution, 8)
        dt = self.star_chart.current_time() if hasattr(self.star_chart, "current_time") else site_now()
        site = self._site_key()
        self._dso_request += 1
        request = self._dso_request
        context = f"{dt:%m/%d %H:%M} · 星等≤{mag_lim:g} · 高度≥{alt_min}°"

        def _compute():
            return filter_dso_for_night(dt, mag_limit=mag_lim, min_alt=alt_min, user_bortle=user_bortle)

        def _fnum(v, default=0.0):
            try:
                f = float(v)
            except (TypeError, ValueError):
                return default
            return f if f == f else default

        def _on_done(targets):
            if (not isValid(self) or not isValid(self.dso_list_label)
                    or request != self._dso_request or site != self._site_key()):
                return
            try:
                if not targets:
                    self.dso_list_label.setText(f"{context}\n未找到满足条件的目标")
                    return
                lines = [context, f"🎯 找到 {len(targets)} 个目标"]
                hints = dict.fromkeys(t["observing_hint"] for t in targets[:20] if t.get("observing_hint"))
                lines.extend(hints)
                for t in targets[:20]:
                    if not isinstance(t, dict):
                        continue
                    dl = _fnum(t.get("dist_ly"), 0.0)
                    # 距离未知时不能拼出 "未知ly" 这种病句，单位要连同数值一起给出
                    if dl > 10000:
                        d = f"{dl / 1000:.0f}kly"
                    elif dl > 0:
                        d = f"{dl:.0f}ly"
                    else:
                        d = "距离未知"
                    # 显示名：有中文名的 Messier/亮天体优先（M031 仙女座星系），
                    # 否则退到 M031 (NGC0224) 形式；宽度截断保证列对齐。
                    _cn = (t.get("cn") or "").strip()
                    _disp = _cn or _dso_display_name(t)
                    if len(_disp) > 22:
                        _disp = _disp[:21] + "…"
                    mag = _fnum(t.get("mag"), 99)
                    magnitude = f"Mag{mag:.1f}" if mag < 99 else "星等未知"
                    lines.append(
                        f"  {str(t.get('id', '')):6s} {_disp:8s} "
                        f"{magnitude} Alt{_fnum(t.get('altitude')):.0f}° "
                        f"{d} {t.get('type', '')}"
                    )
                if len(targets) > 20:
                    lines.append(f"  ...及 {len(targets)-20} 个更多目标")
                self.dso_list_label.setText("\n".join(lines))
            except RuntimeError:
                return
            except Exception as e:
                try:
                    self.dso_list_label.setText(f"获取失败: {e}")
                except RuntimeError:
                    pass

        run_in_background(_compute, on_finished=_on_done, on_error=lambda e: None)

    def _update_aircraft_info(self, force=False):
        if not hasattr(self, "ac_label"):
            return
        if getattr(self.star_chart, "is_simulating", lambda: False)():
            self.ac_label.setText("✈ 时间模拟中：不显示实时航班")
            return
        now = site_now()
        if not force and now.timestamp() - self._last_ac_update <= 120:
            self.ac_label.setText(self._cached_ac)
            return
        from app.core.background_worker import run_in_background
        from app.api.adsb_api import add_aircraft_trajectories, apply_cached_aircraft_identities

        self._last_ac_update = now.timestamp()
        site = self._site_key()
        self._ac_request += 1
        request = self._ac_request
        if force:
            self._cached_ac = "正在刷新航班数据..."
        self.ac_label.setText(self._cached_ac)

        def fetch():
            ac = [dict(record) for record in (fetch_aircraft(now) or [])]
            status = get_aircraft_status()
            if ac:
                add_aircraft_trajectories(ac)
                apply_cached_aircraft_identities(ac)
            return ac, status

        def finish(result):
            if request == self._ac_request and not self._live_sidebar_active(site):
                self._last_ac_update = 0
                return
            if request != self._ac_request or not isValid(self.ac_label):
                return
            aircraft, status = result
            if aircraft:
                visible = [a for a in aircraft if a.get("altitude", -90) > 0]
                lines = [f"✈ 追踪 {len(aircraft)} 架  |  可见 {len(visible)} 架"]
                for a in sorted(visible, key=lambda x: -x["altitude"])[:5]:
                    lines.append(f"  {a['callsign']:>6s}  {a.get('altitude_ft',0):.0f}ft"
                                 f"  A{a['altitude']:.0f}°  {a.get('distance_km',0):.0f}km")
                if len(visible) > 5:
                    lines.append(f"  ...及 {len(visible)-5} 架更多")
                self._cached_ac = "\n".join(lines)
            else:
                self._cached_ac = ("✈ 获取失败（请检查网络）" if status == "error"
                                   else "✈ 当前区域无航班数据")
            self._scene.aircraft = aircraft
            self.star_chart._aircraft = aircraft
            if hasattr(self.star_chart, "sync_selected_aircraft"):
                self.star_chart.sync_selected_aircraft()
            if hasattr(self.star_chart, "_compute_aircraft_warnings"):
                self.star_chart._compute_aircraft_warnings()
            self.star_chart.update()
            self.ac_label.setText(self._cached_ac)

        run_in_background(fetch, on_finished=finish, on_error=lambda err: finish(([], "error")))

    def _export_log(self):
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        snap = self._scene.snapshot
        if snap is None or snap.observed_at is None:
            QMessageBox.information(self, "观测日志", "请等星图数据加载完成后再导出。")
            return
        mode = "时间模拟" if getattr(self.star_chart, "is_simulating", lambda: False)() else "实时星空"
        path, _ = QFileDialog.getSaveFileName(self, "导出观测日志", "观测日志.txt", "文本文件 (*.txt)")
        if not path:
            return
        try:
            lines = ["星迹 StarTrail - 观测日志", f"视图: {mode}",
                     f"星图数据时间: {snap.observed_at.isoformat(sep=' ', timespec='seconds')}",
                     f"地点: {snap.city} "
                     f"({abs(snap.latitude):.4f}°{'N' if snap.latitude >= 0 else 'S'}, "
                     f"{abs(snap.longitude):.4f}°{'E' if snap.longitude >= 0 else 'W'})",
                     f"设备: {snap.device_name}", "=" * 40, ""]
            lines.append(f"可见恒星: {len(snap.stars)} 颗")
            for s in snap.stars[:20]:
                lines.append(f"  {s['name']}  Mag:{s.get('mag',0):.1f}  Alt:{s['altitude']:.0f}°  Az:{s['azimuth']:.0f}°")
            lines.append("")
            planets = [p for p in snap.planets if not p.get("synthetic")]
            lines.append(f"行星: {len(planets)} 颗")
            for p in planets:
                lines.append(f"  {p['name']}  Alt:{p['altitude']:.0f}°  Az:{p['azimuth']:.0f}°")
            lines.append("")
            lines.append(f"太阳: Alt {snap.sun['altitude']:.0f}°" if snap.sun else "太阳: 无数据")
            lines.append(f"月亮: Alt {snap.moon['altitude']:.0f}°" if snap.moon else "月亮: 无数据")
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            QMessageBox.information(self, "导出成功", f"日志已保存至:\n{path}")
        except Exception as e:
            QMessageBox.warning(self, "导出失败", str(e))
